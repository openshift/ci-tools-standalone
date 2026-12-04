package syncplanner

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	argov1alpha1 "github.com/argoproj/argo-cd/v3/pkg/apis/application/v1alpha1"
	"github.com/sirupsen/logrus"
	"k8s.io/apimachinery/pkg/util/sets"
	k8syaml "k8s.io/apimachinery/pkg/util/yaml"

	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/gitchanges"
)

// GitopsManagedLabel is required on Argo-synced cluster manifests (resource.selectors).
const GitopsManagedLabel = "ci.openshift.io/gitops-managed"

type Plan struct {
	Name      string
	FullSync  bool
	Resources []argov1alpha1.SyncOperationResource
}

type Planner struct {
	repoDir string
}

func New(repoDir string) *Planner {
	return &Planner{repoDir: repoDir}
}

func (p *Planner) Build(apps map[string]argov1alpha1.Application, changes []gitchanges.FileChange) (map[string]*Plan, error) {
	plans := make(map[string]*Plan, len(apps))
	for name := range apps {
		plans[name] = &Plan{Name: name}
	}

	var planErr error
	for _, change := range changes {
		if strings.HasPrefix(change.Path, "clusters/gitops/apps/") {
			continue
		}
		matched := false
		for name, app := range apps {
			if !p.coversPath(app, change.Path) {
				continue
			}
			logrus.Infof("change %q -> Application %q", change.Path, name)
			matched = true
			if err := p.applyChange(plans[name], change); err != nil {
				planErr = errors.Join(planErr, fmt.Errorf("%s (Application %q): %w", change.Path, name, err))
			}
		}
		if !matched {
			// Deleted app dirs are gone from the PR revision, so ApplicationSet
			// generation yields no Application to match against.
			if change.Status == 'D' {
				continue
			}
			// Only manifests that opt in to GitOps management must belong to an
			// Application. Other files under clusters/ (Makefiles, docs, manifests
			// of clusters not managed by Argo) are not synced by Argo at all.
			managed, err := p.isGitopsManagedManifest(change.Path)
			if err != nil {
				planErr = errors.Join(planErr, fmt.Errorf("%s: %w", change.Path, err))
				continue
			}
			if !managed {
				logrus.Infof("skipping %q: not covered by any Application and not %s=true", change.Path, GitopsManagedLabel)
				continue
			}
			planErr = errors.Join(planErr, fmt.Errorf("file %q is not covered by any Application source path", change.Path))
		}
	}

	for name, plan := range plans {
		if plan.FullSync || len(plan.Resources) > 0 {
			continue
		}
		delete(plans, name)
	}
	return plans, planErr
}

func (p *Planner) coversPath(app argov1alpha1.Application, changedPath string) bool {
	if app.Spec.Source != nil && app.Spec.Source.Path != "" {
		if strings.HasPrefix(changedPath, strings.TrimSuffix(app.Spec.Source.Path, "/")+"/") {
			return true
		}
	}
	for _, source := range app.Spec.Sources {
		if source.Path != "" && strings.HasPrefix(changedPath, strings.TrimSuffix(source.Path, "/")+"/") {
			return true
		}
	}
	return false
}

func (p *Planner) applyChange(plan *Plan, change gitchanges.FileChange) error {
	switch change.Status {
	case 'D':
		plan.FullSync = true
		return nil
	case 'R', 'C':
		plan.FullSync = true
		return nil
	}

	lower := strings.ToLower(change.Path)
	if !strings.HasSuffix(lower, ".yaml") && !strings.HasSuffix(lower, ".yml") {
		plan.FullSync = true
		return nil
	}

	resources, err := p.parseManifestResources(change.Path)
	if err != nil {
		return err
	}
	if len(resources) == 0 {
		plan.FullSync = true
		return nil
	}
	plan.addResources(resources)
	return nil
}

type manifestDocument struct {
	APIVersion string `json:"apiVersion"`
	Kind       string `json:"kind"`
	Metadata   struct {
		Name      string            `json:"name"`
		Namespace string            `json:"namespace"`
		Labels    map[string]string `json:"labels"`
	} `json:"metadata"`
}

func (p *Planner) parseManifestResources(path string) ([]argov1alpha1.SyncOperationResource, error) {
	documents, err := p.manifestDocuments(path)
	if err != nil {
		return nil, err
	}

	var resources []argov1alpha1.SyncOperationResource
	for _, doc := range documents {
		if doc.APIVersion == "" || doc.Kind == "" || doc.Metadata.Name == "" {
			continue
		}
		if doc.Kind == "List" {
			return nil, fmt.Errorf("resource List in %s requires full application sync", path)
		}
		if doc.Metadata.Labels[GitopsManagedLabel] != "true" {
			return nil, fmt.Errorf("resource %s/%s missing label %s=true", doc.Kind, doc.Metadata.Name, GitopsManagedLabel)
		}
		group := ""
		if parts := strings.SplitN(doc.APIVersion, "/", 2); len(parts) == 2 {
			group = parts[0]
		}
		resources = append(resources, argov1alpha1.SyncOperationResource{
			Group:     group,
			Kind:      doc.Kind,
			Name:      doc.Metadata.Name,
			Namespace: doc.Metadata.Namespace,
		})
	}
	return resources, nil
}

// isGitopsManagedManifest reports whether the changed file is a YAML manifest
// with at least one document opting in to GitOps management through the
// GitopsManagedLabel. Non-YAML files and unlabeled manifests are not synced by
// Argo CD and therefore do not need to be covered by an Application.
func (p *Planner) isGitopsManagedManifest(relativePath string) (bool, error) {
	lower := strings.ToLower(relativePath)
	if !strings.HasSuffix(lower, ".yaml") && !strings.HasSuffix(lower, ".yml") {
		return false, nil
	}
	rawDocuments, err := p.rawManifestDocuments(relativePath)
	if err != nil {
		return false, err
	}
	for _, raw := range rawDocuments {
		var doc manifestDocument
		// Valid YAML that is not a manifest (for example a playbook sequence)
		// does not carry labels and cannot be GitOps-managed.
		if err := json.Unmarshal(raw, &doc); err != nil {
			continue
		}
		if doc.Metadata.Labels[GitopsManagedLabel] == "true" {
			return true, nil
		}
	}
	return false, nil
}

func (p *Planner) manifestDocuments(path string) ([]manifestDocument, error) {
	rawDocuments, err := p.rawManifestDocuments(path)
	if err != nil {
		return nil, err
	}
	var documents []manifestDocument
	for _, raw := range rawDocuments {
		var doc manifestDocument
		if err := json.Unmarshal(raw, &doc); err != nil {
			return nil, fmt.Errorf("decode manifest: %w", err)
		}
		documents = append(documents, doc)
	}
	return documents, nil
}

func (p *Planner) rawManifestDocuments(path string) ([][]byte, error) {
	if !filepath.IsAbs(path) {
		path = filepath.Join(p.repoDir, path)
	}
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("%s is not a regular file", path)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}

	decoder := k8syaml.NewYAMLOrJSONDecoder(bytes.NewReader(data), 4096)
	var documents [][]byte
	for {
		var doc json.RawMessage
		if err := decoder.Decode(&doc); err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			return nil, fmt.Errorf("decode manifest: %w", err)
		}
		if len(bytes.TrimSpace(doc)) == 0 || string(bytes.TrimSpace(doc)) == "null" {
			continue
		}
		documents = append(documents, append([]byte(nil), doc...))
	}
	return documents, nil
}

func (p *Plan) addResources(resources []argov1alpha1.SyncOperationResource) {
	seen := sets.New[string]()
	for _, existing := range p.Resources {
		seen.Insert(resourceKey(existing))
	}
	for _, resource := range resources {
		key := resourceKey(resource)
		if seen.Has(key) {
			continue
		}
		seen.Insert(key)
		p.Resources = append(p.Resources, resource)
	}
}

func resourceKey(resource argov1alpha1.SyncOperationResource) string {
	return resource.Group + "|" + resource.Kind + "|" + resource.Namespace + "|" + resource.Name
}
