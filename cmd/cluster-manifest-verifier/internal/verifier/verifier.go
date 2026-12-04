package verifier

import (
	"context"
	"fmt"
	"path/filepath"

	"github.com/sirupsen/logrus"
	utilerrors "k8s.io/apimachinery/pkg/util/errors"
	"sigs.k8s.io/prow/pkg/pod-utils/downwardapi"

	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/argocd"
	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/gitchanges"
	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/gitops"
	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/syncplanner"
)

type Config struct {
	ReleaseRepoDir string
	ArgoCDServer   string
}

type Verifier struct {
	appsetsDir  string
	repoChanges *gitchanges.RepoChanges
	planner     *syncplanner.Planner
	argoServer  string
	revision    string
	pullNumber  int
}

func New(cfg Config) (*Verifier, error) {
	spec, err := downwardapi.ResolveSpecFromEnv()
	if err != nil {
		return nil, fmt.Errorf("resolve prow job spec: %w", err)
	}
	if spec.Refs == nil || len(spec.Refs.Pulls) == 0 {
		return nil, fmt.Errorf("prow job spec has no pull request refs")
	}
	pull := spec.Refs.Pulls[0]
	headRevision := pull.SHA
	baseRevision := spec.Refs.BaseSHA
	// Use the PR head commit instead of refs/pull/<number>/merge: Argo CD resolves
	// revisions through a cached ref advertisement that may not include the PR ref
	// yet, while a commit SHA is fetched directly.
	argocdRevision := headRevision

	return &Verifier{
		appsetsDir: filepath.Join(cfg.ReleaseRepoDir, "clusters", "gitops", "apps"),
		repoChanges: &gitchanges.RepoChanges{
			RepoDir:      cfg.ReleaseRepoDir,
			BaseRevision: baseRevision,
			HeadRevision: headRevision,
		},
		planner:    syncplanner.New(cfg.ReleaseRepoDir),
		argoServer: cfg.ArgoCDServer,
		revision:   argocdRevision,
		pullNumber: pull.Number,
	}, nil
}

func (v *Verifier) Run(ctx context.Context) error {
	var errs []error

	apps, err := gitops.LoadApps(v.appsetsDir)
	if err != nil {
		return fmt.Errorf("load gitops apps: %w", err)
	}

	argo, err := argocd.New(argocd.Config{
		Server:     v.argoServer,
		Revision:   v.revision,
		PullNumber: v.pullNumber,
		Projects:   apps.AppProjects,
	})
	if err != nil {
		return err
	}
	defer func() {
		cleanupCtx, cancel := argocd.CleanupContext(ctx)
		defer cancel()
		argo.DeleteTemporaryProjects(cleanupCtx)
		if err := argo.Close(); err != nil {
			logrus.WithError(err).Warn("close Argo CD client")
		}
	}()

	logrus.WithFields(logrus.Fields{
		"applicationSets":   len(apps.ApplicationSets),
		"appProjects":       len(apps.AppProjects),
		"applications":      len(apps.Applications),
		"gitRevision":       v.repoChanges.HeadRevision,
		"gitBaseRevision":   v.repoChanges.BaseRevision,
		"argocdGitRevision": argo.Revision(),
	}).Info("loaded gitops apps")

	changes, err := v.repoChanges.List(ctx)
	if err != nil {
		return fmt.Errorf("list PR changes: %w", err)
	}
	if len(changes) == 0 {
		logrus.Info("no changes under clusters/, skipping verification")
		return utilerrors.NewAggregate(errs)
	}

	changedPaths := make([]string, len(changes))
	for i := range changes {
		changedPaths[i] = changes[i].Path
	}
	appsets := gitops.ApplicationSetsForChanges(apps.ApplicationSets, changedPaths)
	logrus.Infof("generating %d of %d ApplicationSet(s)", len(appsets), len(apps.ApplicationSets))

	generated, err := argo.GenerateApplications(ctx, appsets)
	if err != nil {
		return fmt.Errorf("generate applications from ApplicationSets: %w", err)
	}

	appsByName := apps.AllApplications(generated)

	plans, err := v.planner.Build(appsByName, changes)
	if err != nil {
		errs = append(errs, err)
	}

	for name, plan := range plans {
		if err := argo.DryRunSync(ctx, appsByName[name], plan); err != nil {
			errs = append(errs, fmt.Errorf("application %q: %w", name, err))
		}
	}

	return utilerrors.NewAggregate(errs)
}
