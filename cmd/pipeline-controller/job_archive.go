package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"

	v1 "sigs.k8s.io/prow/pkg/apis/prowjobs/v1"
	"sigs.k8s.io/prow/pkg/config"
)

const (
	// deckArchiveOrigin is the public Deck origin used in OpenShift Prow statuses.
	deckArchiveOrigin = "https://prow.ci.openshift.org/view/gs/"
	// archiveLookupTimeout limits all archived job reads in one stage-1 readiness check.
	archiveLookupTimeout = 15 * time.Second
	// maxArchivedJobSize bounds the ProwJob metadata read, not the job's artifacts.
	maxArchivedJobSize = 1 << 20
)

// archivePathSegment restricts job paths to unescaped OpenShift Prow object names.
var archivePathSegment = regexp.MustCompile(`^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$`)

// archiveBucketName rejects paths, URL delimiters and non-GCS bucket names.
var archiveBucketName = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$`)

// archivedJobReader returns nil when a status does not point to a supported archive for the requested job.
type archivedJobReader func(context.Context, string, *v1.Refs, string) (*v1.ProwJob, error)

// archiveHTTPError preserves the status code for retry decisions.
type archiveHTTPError int

func (e archiveHTTPError) Error() string { return fmt.Sprintf("HTTP %d", int(e)) }

// publicJobArchive reads controller-written metadata from one configured public GCS bucket.
type publicJobArchive struct {
	bucket string
	client *http.Client
}

// newPublicJobArchive returns the optional lookup for public OpenShift Prow jobs.
func newPublicJobArchive(bucket string) (archivedJobReader, error) {
	if bucket == "" {
		return nil, nil
	}
	if !archiveBucketName.MatchString(bucket) {
		return nil, fmt.Errorf("invalid public prow job archive bucket %q", bucket)
	}
	archive := publicJobArchive{bucket: bucket, client: &http.Client{Timeout: 4 * time.Second, CheckRedirect: rejectArchiveRedirect}}
	return archive.read, nil
}

// rejectArchiveRedirect keeps archive requests on the configured storage endpoint.
func rejectArchiveRedirect(*http.Request, []*http.Request) error {
	return http.ErrUseLastResponse
}

// read uses the exact expected Deck path and never requests the URL supplied by GitHub.
func (a publicJobArchive) read(ctx context.Context, target string, refs *v1.Refs, job string) (*v1.ProwJob, error) {
	if refs == nil || len(refs.Pulls) != 1 || refs.Pulls[0].Number <= 0 || !archivePathSegment.MatchString(refs.Org) ||
		!archivePathSegment.MatchString(refs.Repo) || !archivePathSegment.MatchString(job) {
		return nil, nil
	}
	repoPath := refs.Org + "_" + refs.Repo + "/"
	if refs.Org == "openshift" && refs.Repo == "origin" {
		repoPath = "" // The public bucket uses the single-repo layout for its default repository.
	}
	path := fmt.Sprintf("%s/pr-logs/pull/%s%d/%s/", a.bucket, repoPath, refs.Pulls[0].Number, job)
	buildID, ok := strings.CutPrefix(target, deckArchiveOrigin+path)
	if !ok {
		return nil, nil
	}
	buildID = strings.TrimSuffix(buildID, "/")
	if number, err := strconv.ParseUint(buildID, 10, 64); err != nil || strconv.FormatUint(number, 10) != buildID {
		return nil, nil
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, "https://storage.googleapis.com/"+path+buildID+"/"+v1.ProwJobFile, nil)
	if err != nil {
		return nil, fmt.Errorf("creating archive request: %w", err)
	}
	resp, err := a.client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("reading %s build %s: %w", job, buildID, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("reading %s build %s: %w", job, buildID, archiveHTTPError(resp.StatusCode))
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxArchivedJobSize+1))
	if err != nil {
		return nil, fmt.Errorf("reading archived job metadata: %w", err)
	}
	if len(data) > maxArchivedJobSize {
		return nil, fmt.Errorf("archived job metadata exceeds %d bytes", maxArchivedJobSize)
	}
	var result v1.ProwJob
	if err := json.Unmarshal(data, &result); err != nil {
		return nil, fmt.Errorf("decoding archived job metadata: %w", err)
	}
	if result.Status.BuildID != buildID || result.Status.URL != target {
		return nil, nil
	}
	return &result, nil
}

// matchesArchivedSuccess requires a successful presubmit for this exact PR revision and base branch.
func matchesArchivedSuccess(job *v1.ProwJob, presubmit config.Presubmit, refs *v1.Refs) bool {
	if job == nil || job.Status.State != v1.SuccessState || !job.Complete() ||
		job.Spec.Type != v1.PresubmitJob || !job.Spec.Report || job.Spec.Job != presubmit.Name ||
		job.Spec.Context != presubmit.Context || job.Spec.Refs == nil {
		return false
	}
	actual := job.Spec.Refs
	return actual.Org == refs.Org && actual.Repo == refs.Repo && actual.BaseRef == refs.BaseRef && len(actual.Pulls) == 1 &&
		actual.Pulls[0].Number == refs.Pulls[0].Number && actual.Pulls[0].SHA == refs.Pulls[0].SHA
}
