package argocd

import (
	"errors"
	"testing"

	"github.com/google/go-cmp/cmp"
)

func TestIsTransientGitLockError(t *testing.T) {
	testCases := []struct {
		name string
		err  error
		want bool
	}{
		{
			name: "nil",
			err:  nil,
			want: false,
		},
		{
			name: "unrelated",
			err:  errors.New("rpc error: code = InvalidArgument desc = bad application set"),
			want: false,
		},
		{
			name: "index.lock File exists",
			err: errors.New(`failed to checkout revision: failed to create symbolic-ref HEAD Temporary error: ` +
				`failed to run command: /usr/bin/git symbolic-ref HEAD refs/heads/...: ` +
				`error: Unable to create '.../.git/index.lock': File exists.`),
			want: true,
		},
		{
			name: "HEAD.lock File exists",
			err:  errors.New(`error: Unable to create '/tmp/repo/.git/HEAD.lock': File exists.`),
			want: true,
		},
		{
			name: "generic lock File exists",
			err:  errors.New(`Unable to create '/tmp/repo/.git/shallow.lock': File exists.`),
			want: true,
		},
		{
			name: "index.lock permission denied",
			err:  errors.New(`error: Unable to create '.../.git/index.lock': Permission denied.`),
			want: false,
		},
	}
	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			got := isTransientGitLockError(tc.err)
			if diff := cmp.Diff(tc.want, got); diff != "" {
				t.Fatalf("isTransientGitLockError() mismatch (-want +got):\n%s", diff)
			}
		})
	}
}

func TestIsTransientRPCError(t *testing.T) {
	testCases := []struct {
		name string
		err  error
		want bool
	}{
		{
			name: "nil",
			err:  nil,
			want: false,
		},
		{
			name: "unavailable",
			err:  errors.New(`rpc error: code = Unavailable desc = connection error`),
			want: true,
		},
		{
			name: "deadline exceeded",
			err:  errors.New(`rpc error: code = DeadlineExceeded desc = context deadline exceeded`),
			want: true,
		},
		{
			name: "eof",
			err:  errors.New(`rpc error: code = Unknown desc = Post "https://example.com": EOF`),
			want: true,
		},
		{
			name: "connection refused",
			err:  errors.New(`rpc error: code = Unavailable desc = dial tcp 1.2.3.4:443: connect: connection refused`),
			want: true,
		},
		{
			name: "git lock",
			err:  errors.New(`unable to checkout: Unable to create 'index.lock': File exists`),
			want: true,
		},
		{
			name: "permission denied",
			err:  errors.New(`rpc error: code = PermissionDenied desc = permission denied`),
			want: false,
		},
		{
			name: "missing label",
			err:  errors.New(`resource ConfigMap/test missing label ci.openshift.io/gitops-managed=true`),
			want: false,
		},
	}
	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			got := isTransientRPCError(tc.err)
			if diff := cmp.Diff(tc.want, got); diff != "" {
				t.Fatalf("isTransientRPCError() mismatch (-want +got):\n%s", diff)
			}
		})
	}
}

func TestIsStaleApplicationError(t *testing.T) {
	testCases := []struct {
		name string
		err  error
		want bool
	}{
		{
			name: "nil",
			err:  nil,
			want: false,
		},
		{
			name: "already exists",
			err:  errors.New(`rpc error: code = AlreadyExists desc = application already exists`),
			want: true,
		},
		{
			name: "existing application spec is different",
			err:  errors.New(`rpc error: code = InvalidArgument desc = existing application spec is different, use upsert flag to force update`),
			want: true,
		},
		{
			name: "other invalid argument",
			err:  errors.New(`rpc error: code = InvalidArgument desc = invalid application spec`),
			want: false,
		},
		{
			name: "permission denied",
			err:  errors.New("permission denied"),
			want: false,
		},
	}
	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			got := isStaleApplicationError(tc.err)
			if diff := cmp.Diff(tc.want, got); diff != "" {
				t.Fatalf("isStaleApplicationError() mismatch (-want +got):\n%s", diff)
			}
		})
	}
}

func TestRebaseProjectPolicy(t *testing.T) {
	testCases := []struct {
		name    string
		policy  string
		oldName string
		newName string
		want    string
	}{
		{
			name:    "project-qualified subject and wildcard object",
			policy:  "p, proj:example:reader, applications, get, example/*, allow",
			oldName: "example",
			newName: "cmv-pr-1-example",
			want:    "p, proj:cmv-pr-1-example:reader, applications, get, cmv-pr-1-example/*, allow",
		},
		{
			name:    "namespace-scoped object",
			policy:  "p, proj:example:writer, applications, sync, example/openshift-gitops/my-app, allow",
			oldName: "example",
			newName: "temp",
			want:    "p, proj:temp:writer, applications, sync, temp/openshift-gitops/my-app, allow",
		},
		{
			name:    "unrelated project",
			policy:  "p, proj:other:reader, applications, get, other/*, allow",
			oldName: "example",
			newName: "temp",
			want:    "p, proj:other:reader, applications, get, other/*, allow",
		},
		{
			name:    "malformed policy",
			policy:  "p, proj:example:reader",
			oldName: "example",
			newName: "temp",
			want:    "p, proj:example:reader",
		},
	}
	for _, tc := range testCases {
		t.Run(tc.name, func(t *testing.T) {
			got := rebaseProjectPolicy(tc.policy, tc.oldName, tc.newName)
			if diff := cmp.Diff(tc.want, got); diff != "" {
				t.Fatalf("rebaseProjectPolicy() mismatch (-want +got):\n%s", diff)
			}
		})
	}
}
