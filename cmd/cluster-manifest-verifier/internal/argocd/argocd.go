package argocd

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"

	synccommon "github.com/argoproj/argo-cd/gitops-engine/pkg/sync/common"
	argocdclient "github.com/argoproj/argo-cd/v3/pkg/apiclient"
	"github.com/argoproj/argo-cd/v3/pkg/apiclient/application"
	"github.com/argoproj/argo-cd/v3/pkg/apiclient/applicationset"
	"github.com/argoproj/argo-cd/v3/pkg/apiclient/project"
	argov1alpha1 "github.com/argoproj/argo-cd/v3/pkg/apis/application/v1alpha1"
	"github.com/sirupsen/logrus"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	"github.com/openshift/ci-tools-standalone/cmd/cluster-manifest-verifier/internal/syncplanner"
)

const (
	gitopsNamespace     = "openshift-gitops"
	syncPollInterval    = 2 * time.Second
	syncTimeout         = 5 * time.Minute
	tempAppNamePrefix   = "cmv-pr-"
	tempProjectPrefix   = "cmv-pr-"
	rpcRetries          = 5
	rpcRetryWait        = 2 * time.Second
	transientGetRetries = 5
	cleanupTimeout      = 2 * time.Minute
)

type Config struct {
	Server     string
	Revision   string
	PullNumber int
	// Projects are the AppProject definitions from the pull request. Dry-run
	// syncs are validated against temporary copies of them, because the live
	// AppProject may not include changes from the pull request yet.
	Projects []argov1alpha1.AppProject
}

type Client struct {
	revision      string
	pullNumber    int
	appsetClient  applicationset.ApplicationSetServiceClient
	appClient     application.ApplicationServiceClient
	projectClient project.ProjectServiceClient
	projects      map[string]argov1alpha1.AppProject
	tempProjects  []string
	close         func() error
}

func New(cfg Config) (*Client, error) {
	authToken := strings.TrimSpace(os.Getenv("ARGOCD_AUTH_TOKEN"))
	if authToken == "" {
		return nil, errors.New("ARGOCD_AUTH_TOKEN is required")
	}

	client, err := argocdclient.NewClient(&argocdclient.ClientOptions{
		ServerAddr: cfg.Server,
		AuthToken:  authToken,
		GRPCWeb:    true,
	})
	if err != nil {
		return nil, fmt.Errorf("create Argo CD client: %w", err)
	}

	appsetCloser, appsetClient, err := client.NewApplicationSetClient()
	if err != nil {
		return nil, fmt.Errorf("create ApplicationSet client: %w", err)
	}

	appCloser, appClient, err := client.NewApplicationClient()
	if err != nil {
		return nil, errors.Join(fmt.Errorf("create Application client: %w", err), appsetCloser.Close())
	}

	projectCloser, projectClient, err := client.NewProjectClient()
	if err != nil {
		return nil, errors.Join(fmt.Errorf("create Project client: %w", err), appsetCloser.Close(), appCloser.Close())
	}

	projects := make(map[string]argov1alpha1.AppProject, len(cfg.Projects))
	for _, appProject := range cfg.Projects {
		if appProject.Name != "" {
			projects[appProject.Name] = appProject
		}
	}

	return &Client{
		revision:      cfg.Revision,
		pullNumber:    cfg.PullNumber,
		appsetClient:  appsetClient,
		appClient:     appClient,
		projectClient: projectClient,
		projects:      projects,
		close: func() error {
			return errors.Join(appsetCloser.Close(), appCloser.Close(), projectCloser.Close())
		},
	}, nil
}

func (c *Client) Close() error {
	if c.close == nil {
		return nil
	}
	return c.close()
}

func (c *Client) Revision() string {
	return c.revision
}

func (c *Client) GenerateApplications(ctx context.Context, applicationSets []argov1alpha1.ApplicationSet) ([]argov1alpha1.Application, error) {
	var generated []argov1alpha1.Application
	var genErr error
	for _, appset := range applicationSets {
		appset, err := c.applicationSetForGenerate(appset)
		if err != nil {
			genErr = errors.Join(genErr, fmt.Errorf("ApplicationSet %q: %w", appset.Name, err))
			continue
		}

		resp, err := c.generateWithRetry(ctx, &appset)
		if err != nil {
			genErr = errors.Join(genErr, fmt.Errorf("ApplicationSet %q: %w", appset.Name, err))
			continue
		}
		logrus.Infof("ApplicationSet %q: generated %d application(s)", appset.Name, len(resp.Applications))
		for _, app := range resp.Applications {
			if app != nil {
				generated = append(generated, *app)
			}
		}
	}
	return generated, genErr
}

// generateWithRetry calls ApplicationSet.Generate, retrying transient failures.
func (c *Client) generateWithRetry(ctx context.Context, appset *argov1alpha1.ApplicationSet) (*applicationset.ApplicationSetGenerateResponse, error) {
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		resp, err := c.appsetClient.Generate(ctx, &applicationset.ApplicationSetGenerateRequest{
			ApplicationSet: appset,
		})
		if err == nil {
			return resp, nil
		}
		lastErr = err
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return nil, err
		}
		logrus.WithError(err).WithFields(logrus.Fields{
			"applicationSet": appset.Name,
			"attempt":        attempt,
		}).Warn("ApplicationSet generate failed transiently; retrying")
		if err := waitForRetry(ctx); err != nil {
			return nil, err
		}
	}
	return nil, lastErr
}

// isTransientRPCError reports whether err is a transient Argo CD API or shared
// git working tree failure that is worth retrying.
func isTransientRPCError(err error) bool {
	if err == nil {
		return false
	}
	if isTransientGitLockError(err) {
		return true
	}
	msg := err.Error()
	for _, marker := range []string{
		"code = Unavailable",
		"code = DeadlineExceeded",
		"EOF",
		"connection refused",
		"authentication handshake failed",
		"context deadline exceeded",
		"i/o timeout",
		// The GRPCWeb transport reports non-2xx HTTP responses directly.
		"failed with status code 502",
		"failed with status code 503",
		"failed with status code 504",
	} {
		if strings.Contains(msg, marker) {
			return true
		}
	}
	return false
}

// isTransientGitLockError reports whether err looks like a concurrent git
// checkout race on Argo CD's on-disk repository cache (index.lock / HEAD.lock).
// Permanent failures such as permission denied on a lock file are not retried.
func isTransientGitLockError(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	// Git lock contention always includes "File exists"; do not treat other
	// .lock failures (for example permission denied) as transient.
	return strings.Contains(msg, "File exists") && strings.Contains(msg, ".lock")
}

// CleanupContext returns a context for cleanup operations that ignores the
// cancellation of the run context but is bounded by a timeout.
func CleanupContext(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), cleanupTimeout)
}

func waitForRetry(ctx context.Context) error {
	timer := time.NewTimer(rpcRetryWait)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

// DryRunSync creates a temporary Application from source (PR revision, unique name),
// dry-run syncs it, then deletes it. The live Application is never touched.
func (c *Client) DryRunSync(ctx context.Context, source argov1alpha1.Application, plan *syncplanner.Plan) error {
	temp := c.temporaryApplication(source)
	project, err := c.temporaryProject(ctx, source.Spec.Project)
	if err != nil {
		return err
	}
	temp.Spec.Project = project

	if plan.FullSync {
		logrus.Infof("Application %q: dry-run syncing full application as %q (non-resource change in PR)", source.Name, temp.Name)
	} else {
		logrus.Infof("Application %q: dry-run syncing %d changed resource(s) as %q", source.Name, len(plan.Resources), temp.Name)
	}

	if err := c.createApplication(ctx, &temp); err != nil {
		return fmt.Errorf("create temporary application %q: %w", temp.Name, err)
	}

	defer func() {
		// The run context may already be canceled, but the temporary application
		// still has to be removed before the temporary AppProject can be deleted.
		cleanupCtx, cancel := CleanupContext(ctx)
		defer cancel()
		if err := c.deleteApplication(cleanupCtx, temp.Name); err != nil {
			logrus.WithError(err).Warnf("delete temporary application %q", temp.Name)
		} else {
			logrus.Infof("deleted temporary application %q", temp.Name)
		}
	}()

	if err := c.syncApplication(ctx, c.syncRequest(&temp, plan)); err != nil {
		return fmt.Errorf("start dry-run sync: %w", err)
	}
	return c.waitForSyncOperation(ctx, temp.Name)
}

func (c *Client) createApplication(ctx context.Context, app *argov1alpha1.Application) error {
	validate := true
	upsert := true
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		_, err := c.appClient.Create(ctx, &application.ApplicationCreateRequest{
			Application: app,
			Upsert:      &upsert,
			Validate:    &validate,
		})
		if err == nil {
			return nil
		}
		lastErr = err
		// A previous run may have left the temporary application behind with a
		// different spec. Argo CD reports that either as AlreadyExists or as
		// InvalidArgument "existing application spec is different".
		if isStaleApplicationError(err) {
			if err := c.deleteApplication(ctx, app.Name); err != nil {
				return err
			}
			continue
		}
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return err
		}
		logrus.WithError(err).Warnf("create temporary application %q failed transiently; retrying", app.Name)
		if err := waitForRetry(ctx); err != nil {
			return err
		}
	}
	return lastErr
}

func (c *Client) deleteApplication(ctx context.Context, name string) error {
	cascade := false
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		_, err := c.appClient.Delete(ctx, &application.ApplicationDeleteRequest{
			Name:         &name,
			AppNamespace: new(gitopsNamespace),
			Cascade:      &cascade,
		})
		if err == nil || isNotFoundError(err) {
			return nil
		}
		lastErr = err
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return err
		}
		logrus.WithError(err).Warnf("delete temporary application %q failed transiently; retrying", name)
		if err := waitForRetry(ctx); err != nil {
			return err
		}
	}
	return lastErr
}

func (c *Client) syncApplication(ctx context.Context, req *application.ApplicationSyncRequest) error {
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		_, err := c.appClient.Sync(ctx, req)
		if err == nil {
			return nil
		}
		lastErr = err
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return err
		}
		logrus.WithError(err).Warnf("start dry-run sync for %q failed transiently; retrying", *req.Name)
		if err := waitForRetry(ctx); err != nil {
			return err
		}
	}
	return lastErr
}

func isStaleApplicationError(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	return strings.Contains(msg, "AlreadyExists") || strings.Contains(msg, "existing application spec is different")
}

func isNotFoundError(err error) bool {
	return err != nil && (strings.Contains(err.Error(), "NotFound") || strings.Contains(err.Error(), "not found"))
}

func (c *Client) temporaryApplication(source argov1alpha1.Application) argov1alpha1.Application {
	app := *source.DeepCopy()
	app.ObjectMeta = metav1.ObjectMeta{
		Name:      fmt.Sprintf("%s%d-%s", tempAppNamePrefix, c.pullNumber, source.Name),
		Namespace: gitopsNamespace,
	}
	app.Status = argov1alpha1.ApplicationStatus{}
	app.Operation = nil
	app.Spec.SyncPolicy = nil

	if app.Spec.Source != nil {
		app.Spec.Source.TargetRevision = c.revision
	}
	for i := range app.Spec.Sources {
		app.Spec.Sources[i].TargetRevision = c.revision
	}
	return app
}

// temporaryProject creates a copy of the AppProject as defined in the pull
// request and returns its name. Argo CD validates a dry-run sync against the
// live AppProject, which does not include AppProject changes from the pull
// request yet. If the copy cannot be created the live project is used, so a
// restriction of the verifier token does not fail the verification.
func (c *Client) temporaryProject(ctx context.Context, name string) (string, error) {
	definition, ok := c.projects[name]
	if !ok {
		return name, nil
	}
	tempName := fmt.Sprintf("%s%d-%s", tempProjectPrefix, c.pullNumber, name)
	for _, existing := range c.tempProjects {
		if existing == tempName {
			return tempName, nil
		}
	}

	temp := *definition.DeepCopy()
	temp.ObjectMeta = metav1.ObjectMeta{Name: tempName, Namespace: gitopsNamespace}
	temp.Status = argov1alpha1.AppProjectStatus{}
	rebaseProjectPolicies(&temp, name, tempName)
	if err := c.createProject(ctx, &temp); err != nil {
		// A verifier token without project permissions cannot create the copy;
		// fall back to the live project. Any other error must be reported.
		if isAuthorizationError(err) {
			logrus.WithError(err).Warnf("create temporary AppProject for %q; validating against the live project", name)
			return name, nil
		}
		return "", fmt.Errorf("create temporary AppProject for %q: %w", name, err)
	}
	c.tempProjects = append(c.tempProjects, tempName)
	logrus.Infof("created temporary AppProject %q from pull request definition of %q", tempName, name)
	return tempName, nil
}

// rebaseProjectPolicies rewrites project-qualified RBAC policies to the
// temporary project name. Argo CD requires both the subject and the object of a
// policy to reference the project that owns it.
func rebaseProjectPolicies(appProject *argov1alpha1.AppProject, oldName, newName string) {
	for i := range appProject.Spec.Roles {
		for j, policy := range appProject.Spec.Roles[i].Policies {
			appProject.Spec.Roles[i].Policies[j] = rebaseProjectPolicy(policy, oldName, newName)
		}
	}
}

func rebaseProjectPolicy(policy, oldName, newName string) string {
	parts := strings.Split(policy, ",")
	if len(parts) != 6 {
		return policy
	}
	parts[1] = strings.Replace(parts[1], "proj:"+oldName+":", "proj:"+newName+":", 1)
	if object := strings.TrimSpace(parts[4]); object == oldName || strings.HasPrefix(object, oldName+"/") {
		parts[4] = strings.Replace(parts[4], object, newName+strings.TrimPrefix(object, oldName), 1)
	}
	return strings.Join(parts, ",")
}

func isAuthorizationError(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	for _, marker := range []string{"PermissionDenied", "permission denied", "Forbidden", "forbidden", "Unauthorized", "unauthorized"} {
		if strings.Contains(msg, marker) {
			return true
		}
	}
	return false
}

func (c *Client) createProject(ctx context.Context, appProject *argov1alpha1.AppProject) error {
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		_, err := c.projectClient.Create(ctx, &project.ProjectCreateRequest{
			Project: appProject,
			Upsert:  true,
		})
		if err == nil {
			return nil
		}
		lastErr = err
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return err
		}
		logrus.WithError(err).Warnf("create temporary AppProject %q failed transiently; retrying", appProject.Name)
		if err := waitForRetry(ctx); err != nil {
			return err
		}
	}
	return lastErr
}

// DeleteTemporaryProjects removes the temporary AppProjects created for the
// verification. It must run after all temporary Applications are deleted.
func (c *Client) DeleteTemporaryProjects(ctx context.Context) {
	for i := len(c.tempProjects) - 1; i >= 0; i-- {
		name := c.tempProjects[i]
		if err := c.deleteProject(ctx, name); err != nil {
			logrus.WithError(err).Warnf("delete temporary AppProject %q", name)
			continue
		}
		logrus.Infof("deleted temporary AppProject %q", name)
	}
	c.tempProjects = nil
}

func (c *Client) deleteProject(ctx context.Context, name string) error {
	var lastErr error
	for attempt := 1; attempt <= rpcRetries; attempt++ {
		_, err := c.projectClient.Delete(ctx, &project.ProjectQuery{Name: name})
		if err == nil || isNotFoundError(err) {
			return nil
		}
		lastErr = err
		if !isTransientRPCError(err) || attempt == rpcRetries {
			return err
		}
		logrus.WithError(err).Warnf("delete temporary AppProject %q failed transiently; retrying", name)
		if err := waitForRetry(ctx); err != nil {
			return err
		}
	}
	return lastErr
}

func (c *Client) applicationSetForGenerate(appset argov1alpha1.ApplicationSet) (argov1alpha1.ApplicationSet, error) {
	if appset.Namespace != gitopsNamespace {
		return appset, fmt.Errorf("metadata.namespace must be %q, got %q", gitopsNamespace, appset.Namespace)
	}
	for i := range appset.Spec.Generators {
		appset.Spec.Generators[i] = c.setGeneratorRevision(appset.Spec.Generators[i])
	}
	if appset.Spec.Template.Spec.Source != nil {
		appset.Spec.Template.Spec.Source.TargetRevision = c.revision
	}
	for i := range appset.Spec.Template.Spec.Sources {
		appset.Spec.Template.Spec.Sources[i].TargetRevision = c.revision
	}
	return appset, nil
}

func (c *Client) setGeneratorRevision(gen argov1alpha1.ApplicationSetGenerator) argov1alpha1.ApplicationSetGenerator {
	if gen.Git != nil {
		git := *gen.Git
		git.Revision = c.revision
		gen.Git = &git
	}
	if gen.Matrix != nil {
		for i := range gen.Matrix.Generators {
			gen.Matrix.Generators[i] = c.setNestedGeneratorRevision(gen.Matrix.Generators[i])
		}
	}
	if gen.Merge != nil {
		for i := range gen.Merge.Generators {
			gen.Merge.Generators[i] = c.setNestedGeneratorRevision(gen.Merge.Generators[i])
		}
	}
	return gen
}

func (c *Client) setNestedGeneratorRevision(gen argov1alpha1.ApplicationSetNestedGenerator) argov1alpha1.ApplicationSetNestedGenerator {
	if gen.Git == nil {
		return gen
	}
	git := *gen.Git
	git.Revision = c.revision
	gen.Git = &git
	return gen
}

func (c *Client) syncRequest(app *argov1alpha1.Application, plan *syncplanner.Plan) *application.ApplicationSyncRequest {
	dryRun := true
	req := &application.ApplicationSyncRequest{
		Name:         &app.Name,
		AppNamespace: new(gitopsNamespace),
		DryRun:       &dryRun,
		Revision:     &c.revision,
	}
	if !plan.FullSync {
		for i := range plan.Resources {
			req.Resources = append(req.Resources, &plan.Resources[i])
		}
	}
	return req
}

func (c *Client) waitForSyncOperation(ctx context.Context, name string) error {
	ctx, cancel := context.WithTimeout(ctx, syncTimeout)
	defer cancel()

	ticker := time.NewTicker(syncPollInterval)
	defer ticker.Stop()

	transientGets := 0
	for {
		app, err := c.appClient.Get(ctx, &application.ApplicationQuery{
			Name:         &name,
			AppNamespace: new(gitopsNamespace),
		})
		if err != nil {
			if isTransientRPCError(err) && transientGets < transientGetRetries {
				transientGets++
				logrus.WithError(err).Warnf("get application %q status failed transiently; retrying", name)
			} else {
				return fmt.Errorf("get application status: %w", err)
			}
		} else {
			transientGets = 0
			op := app.Status.OperationState
			if op != nil && op.Phase.Completed() {
				if op.Phase.Successful() {
					logrus.Infof("Application %q: dry-run sync succeeded", name)
					return nil
				}
				return fmt.Errorf("dry-run sync failed: phase=%s message=%q%s",
					op.Phase, op.Message, formatFailedSyncResources(op.SyncResult))
			}
		}

		select {
		case <-ctx.Done():
			return fmt.Errorf("timed out waiting for dry-run sync: %w", ctx.Err())
		case <-ticker.C:
		}
	}
}

func formatFailedSyncResources(result *argov1alpha1.SyncOperationResult) string {
	if result == nil {
		return ""
	}
	var failed []string
	for _, resource := range result.Resources {
		if resource.Status == synccommon.ResultCodeSyncFailed {
			failed = append(failed, fmt.Sprintf("%s/%s in %s: %s",
				resource.Kind, resource.Name, resource.Namespace, resource.Message))
		}
	}
	if len(failed) == 0 {
		return ""
	}
	return "; failed resources: " + strings.Join(failed, "; ")
}
