package control

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type fakeCommentCommands struct {
	fakeTasks
	Calls   atomic.Int32
	Ticks   atomic.Int32
	Failure error
}

func (f *fakeCommentCommands) CommentCommand(_ context.Context, action string, input any) (json.RawMessage, error) {
	f.Calls.Add(1)
	if action == "tick" {
		f.Ticks.Add(1)
	}
	return json.RawMessage(`{"status":"OK"}`), f.Failure
}

type fakeCommentWake struct {
	fakeArchive
	Pending   bool
	WakeCalls atomic.Int32
	Failure   error
}

func (f *fakeCommentWake) CommentCommandsPending(_ context.Context, repo int64, since time.Time) (bool, error) {
	f.WakeCalls.Add(1)
	return f.Pending, f.Failure
}
func TestCommentReadDoesNotExecute(t *testing.T) {
	a, _, r := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	w := request(a, "GET", "/api/comment-commands", "", false)
	if w.Code != 200 || b.Ticks.Load() != 0 || r.Calls.Load() != 0 {
		t.Fatal(w.Code)
	}
}
func TestCommentTickNeedsCSRF(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	w := request(a, "POST", "/api/comment-commands/tick", `{"confirm":true}`, false)
	if w.Code != 403 || b.Calls.Load() != 0 {
		t.Fatal(w.Code)
	}
}
func TestCommentTickNeedsConfirmation(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	w := request(a, "POST", "/api/comment-commands/tick", `{}`, true)
	if w.Code != 400 || b.Calls.Load() != 0 {
		t.Fatal(w.Code)
	}
}
func TestCommentRejectsShellAndMerge(t *testing.T) {
	for _, action := range []string{"shell", "approve", "merge", "close"} {
		t.Run(action, func(t *testing.T) {
			a, _, _ := testApp(t)
			b := &fakeCommentCommands{}
			a.Tasks = b
			w := request(a, "POST", "/api/comment-commands/"+action, `{"confirm":true}`, true)
			if w.Code != 400 || b.Calls.Load() != 0 {
				t.Fatal(w.Code)
			}
		})
	}
}
func TestCommentRejectsExtraFields(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	w := request(a, "POST", "/api/comment-commands/tick", `{"confirm":true,"command":"anything"}`, true)
	if w.Code != 400 || b.Calls.Load() != 0 {
		t.Fatal(w.Code)
	}
}
func TestCommentTickRespectsBusy(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	a.busy = true
	w := request(a, "POST", "/api/comment-commands/tick", `{"confirm":true}`, true)
	if w.Code != 409 || b.Calls.Load() != 0 {
		t.Fatal(w.Code)
	}
}
func TestCommentSettingsValidateInterval(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	a.Tasks = b
	for _, body := range []string{`{"confirm":true,"enabled":true,"interval_seconds":1}`, `{"confirm":true,"interval_seconds":30}`} {
		w := request(a, "POST", "/api/comment-commands/settings", body, true)
		if w.Code != 400 {
			t.Fatal(w.Code)
		}
	}
	if b.Calls.Load() != 0 {
		t.Fatal("invalid settings called Python")
	}
}
func TestCommentRedactsInternalError(t *testing.T) {
	a, _, _ := testApp(t)
	a.Tasks = &fakeCommentCommands{Failure: errors.New("postgres://secret")}
	w := request(a, "POST", "/api/comment-commands/tick", `{"confirm":true}`, true)
	if strings.Contains(w.Body.String(), "secret") {
		t.Fatal(w.Body.String())
	}
}
func setupCommandLoop(t *testing.T, a *App, enabled bool) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(a.Store.Root, "profiles"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(a.Store.Root, "profiles/sample.json"), []byte(`{"id":"sample","repository_id":44}`), 0600); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(commentPolicy{Version: 1, Enabled: enabled, Interval: 30, Profiles: []string{"sample"}, ActivatedAt: "2026-12-31T00:00:00Z"})
	if err := os.WriteFile(filepath.Join(a.Store.Root, "command-policy.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
}
func TestCommentIdleGoPollDoesNotLaunchPython(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	source := &fakeCommentWake{}
	a.Tasks = b
	a.Archive = source
	setupCommandLoop(t, a, true)
	ctx, cancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
	defer cancel()
	a.CommandLoop(ctx)
	if b.Calls.Load() != 0 || source.WakeCalls.Load() != 1 {
		t.Fatal(b.Calls.Load(), source.WakeCalls.Load())
	}
}
func TestCommentReadyWorkLaunchesOneFixedTick(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	source := &fakeCommentWake{Pending: true}
	a.Tasks = b
	a.Archive = source
	setupCommandLoop(t, a, true)
	ctx, cancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
	defer cancel()
	a.CommandLoop(ctx)
	if b.Ticks.Load() != 1 {
		t.Fatal(b.Ticks.Load())
	}
}
func TestCommentDisabledDoesNotPollOrRun(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	source := &fakeCommentWake{Pending: true}
	a.Tasks = b
	a.Archive = source
	setupCommandLoop(t, a, false)
	ctx, cancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
	defer cancel()
	a.CommandLoop(ctx)
	if b.Calls.Load() != 0 || source.WakeCalls.Load() != 0 {
		t.Fatal(b.Calls.Load(), source.WakeCalls.Load())
	}
}
func TestCommentWakeFailureDoesNotStartPython(t *testing.T) {
	a, _, _ := testApp(t)
	b := &fakeCommentCommands{}
	source := &fakeCommentWake{Failure: errors.New("db unavailable")}
	a.Tasks = b
	a.Archive = source
	setupCommandLoop(t, a, true)
	ctx, cancel := context.WithTimeout(context.Background(), 1200*time.Millisecond)
	defer cancel()
	a.CommandLoop(ctx)
	if b.Calls.Load() != 0 {
		t.Fatal(b.Calls.Load())
	}
}
