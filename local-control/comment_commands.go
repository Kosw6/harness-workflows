package control

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

type CommentCommandBackend interface {
	CommentCommand(context.Context, string, any) (json.RawMessage, error)
}
type commentPolicy struct {
	Version     int      `json:"version"`
	Enabled     bool     `json:"enabled"`
	Interval    int      `json:"interval_seconds"`
	Profiles    []string `json:"profiles"`
	ActivatedAt string   `json:"activated_at"`
}
type CommentWakeSource interface {
	CommentCommandsPending(context.Context, int64, time.Time) (bool, error)
}

func (a *NeonArchive) CommentCommandsPending(ctx context.Context, repository int64, since time.Time) (bool, error) {
	var pending bool
	err := a.db.QueryRowContext(ctx, `SELECT COALESCE(bool_or((last_event_id>cursor_event_id AND last_event_at >= $2) OR ready_commands OR merged_work),false) FROM harness.command_work_status WHERE repository_id=$1`, repository, since).Scan(&pending)
	if err != nil {
		return false, errors.New("COMMAND_WAKE_QUERY_UNAVAILABLE")
	}
	return pending, nil
}
func (a *App) commentCommandReady(ctx context.Context, policy commentPolicy) (bool, error) {
	source, ok := a.Archive.(CommentWakeSource)
	if !ok {
		return false, errors.New("COMMAND_WAKE_SOURCE_UNAVAILABLE")
	}
	since, err := time.Parse(time.RFC3339Nano, policy.ActivatedAt)
	if err != nil {
		return false, errors.New("COMMAND_POLICY_INVALID")
	}
	for _, name := range policy.Profiles {
		if !featureProfile.MatchString(name) {
			return false, errors.New("COMMAND_PROFILE_INVALID")
		}
		raw, err := os.ReadFile(filepath.Join(a.Store.Root, "profiles", name+".json"))
		if err != nil || len(raw) > 100000 {
			return false, errors.New("COMMAND_PROFILE_INVALID")
		}
		var profile struct {
			ID           string `json:"id"`
			RepositoryID int64  `json:"repository_id"`
		}
		if json.Unmarshal(raw, &profile) != nil || profile.ID != name || profile.RepositoryID < 1 {
			return false, errors.New("COMMAND_PROFILE_INVALID")
		}
		ready, err := source.CommentCommandsPending(ctx, profile.RepositoryID, since)
		if err != nil {
			return false, err
		}
		if ready {
			return true, nil
		}
	}
	return false, nil
}

func (p *PythonTasks) CommentCommand(parent context.Context, action string, input any) (json.RawMessage, error) {
	if action != "tick" && action != "status" && action != "settings" {
		return nil, errors.New("COMMAND_ACTION_NOT_ALLOWED")
	}
	limit := 2 * time.Minute
	if action == "tick" {
		limit = 30 * time.Minute
	}
	ctx, cancel := context.WithTimeout(parent, limit)
	defer cancel()
	cmd := exec.CommandContext(ctx, p.Python, "-B", "-X", "utf8", "-m", "command_queue", "--root", p.Root, action)
	cmd.Dir = p.Root
	cmd.Env = append(os.Environ(), "PYTHONPATH="+p.Root, "PYTHONDONTWRITEBYTECODE=1", "PYTHONUTF8=1")
	if input != nil {
		raw, err := json.Marshal(input)
		if err != nil {
			return nil, errors.New("COMMAND_INPUT_INVALID")
		}
		cmd.Stdin = bytes.NewReader(raw)
	}
	output := &limitedBuffer{limit: 2_000_000}
	cmd.Stdout = output
	cmd.Stderr = io.Discard
	configureProcess(cmd)
	err := cmd.Run()
	if ctx.Err() != nil {
		return nil, errors.New("COMMAND_OUTCOME_UNCONFIRMED_NO_AUTO_RETRY")
	}
	if err != nil {
		var result struct {
			Error string `json:"error"`
		}
		if json.Unmarshal(output.Bytes(), &result) == nil && safeCode.MatchString(result.Error) {
			return nil, errors.New(result.Error)
		}
		return nil, errors.New("COMMAND_LOCAL_PROCESS_FAILED")
	}
	if !json.Valid(output.Bytes()) {
		return nil, errors.New("COMMAND_RESULT_INVALID")
	}
	return append(json.RawMessage{}, output.Bytes()...), nil
}
func (a *App) commentCommandsRead(w http.ResponseWriter, r *http.Request) {
	backend, ok := a.Tasks.(CommentCommandBackend)
	if !ok {
		reply(w, 503, map[string]string{"error": "COMMAND_NOT_CONFIGURED"})
		return
	}
	data, err := backend.CommentCommand(r.Context(), "status", nil)
	if err != nil {
		reply(w, 503, map[string]string{"error": "COMMAND_READ_UNAVAILABLE"})
		return
	}
	reply(w, 200, data)
}
func (a *App) commentCommandsWrite(w http.ResponseWriter, r *http.Request) {
	backend, ok := a.Tasks.(CommentCommandBackend)
	if !ok {
		reply(w, 503, map[string]string{"error": "COMMAND_NOT_CONFIGURED"})
		return
	}
	action := r.PathValue("action")
	if action != "tick" && action != "settings" {
		reply(w, 400, map[string]string{"error": "COMMAND_ACTION_NOT_ALLOWED"})
		return
	}
	var body struct {
		Confirm  bool  `json:"confirm"`
		Enabled  *bool `json:"enabled"`
		Interval int   `json:"interval_seconds"`
	}
	if decode(w, r, &body) != nil || !body.Confirm {
		reply(w, 400, map[string]string{"error": "EXPLICIT_CONFIRMATION_REQUIRED"})
		return
	}
	var input any
	if action == "settings" {
		if body.Enabled == nil || body.Interval < 10 || body.Interval > 3600 {
			reply(w, 400, map[string]string{"error": "COMMAND_SETTINGS_INVALID"})
			return
		}
		input = map[string]any{"enabled": *body.Enabled, "interval_seconds": body.Interval}
	}
	a.mu.Lock()
	if a.busy {
		a.mu.Unlock()
		reply(w, 409, map[string]string{"error": "CONTROL_BUSY"})
		return
	}
	a.busy = true
	a.mu.Unlock()
	defer func() { a.mu.Lock(); a.busy = false; a.mu.Unlock() }()
	result, err := backend.CommentCommand(r.Context(), action, input)
	if err != nil {
		code := err.Error()
		if !safeCode.MatchString(code) {
			code = "COMMAND_LOCAL_PROCESS_FAILED"
		}
		reply(w, 409, map[string]string{"error": code})
		return
	}
	reply(w, 200, result)
}
func (a *App) CommandLoop(ctx context.Context) {
	backend, ok := a.Tasks.(CommentCommandBackend)
	if !ok {
		return
	}
	timer := time.NewTimer(time.Second)
	defer timer.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
		}
		raw, err := os.ReadFile(filepath.Join(a.Store.Root, "command-policy.json"))
		var policy commentPolicy
		interval := 30
		if err == nil && len(raw) < 8192 && json.Unmarshal(raw, &policy) == nil && policy.Version == 1 && policy.Interval >= 10 && policy.Interval <= 3600 {
			interval = policy.Interval
			if policy.Enabled {
				readCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
				ready, wakeErr := a.commentCommandReady(readCtx, policy)
				cancel()
				if wakeErr != nil {
					_, _ = os.Stderr.WriteString("COMMENT_COMMAND_SOURCE_UNAVAILABLE\n")
				}
				if wakeErr == nil && ready {
					a.mu.Lock()
					run := !a.busy
					if run {
						a.busy = true
					}
					a.mu.Unlock()
					if run {
						_, err = backend.CommentCommand(ctx, "tick", nil)
						a.mu.Lock()
						a.busy = false
						a.mu.Unlock()
						if err != nil {
							_, _ = os.Stderr.WriteString("COMMENT_COMMAND_TICK_NEEDS_REVIEW\n")
						}
					}
				}
			}
		}
		timer.Reset(time.Duration(interval) * time.Second)
	}
}
