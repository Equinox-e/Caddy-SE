package caddy

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
)

func TestRuntimeConfigTransformKeepsSubmittedConfig(t *testing.T) {
	t.Cleanup(func() { _ = Stop() })
	autosave := ConfigAutosavePath
	ConfigAutosavePath = filepath.Join(t.TempDir(), "autosave.json")
	t.Cleanup(func() { ConfigAutosavePath = autosave })
	initial := []byte(`{"@id":"submitted","admin":{"disabled":true,"listen":"127.0.0.1:12345"}}`)
	runtimeListen := "127.0.0.1:12346"
	remove, err := RegisterRuntimeConfigTransform(func(input []byte) ([]byte, error) {
		if !bytes.Contains(input, []byte(`"127.0.0.1:12345"`)) {
			return nil, fmt.Errorf("managed address changed")
		}
		return json.Marshal(map[string]any{"admin": map[string]any{"disabled": true, "listen": runtimeListen}})
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(remove)
	if err := Load(initial, true); err != nil {
		t.Fatal(err)
	}
	assertSubmitted := func() {
		t.Helper()
		var read bytes.Buffer
		if err := readConfig("/config", &read); err != nil || !bytes.Equal(bytes.TrimSpace(read.Bytes()), initial) {
			t.Fatalf("submitted configuration changed: %s (%v)", read.Bytes(), err)
		}
		if rawCfgIndex["submitted"] != "/config" || currentCtx.cfg.Admin.Listen != runtimeListen {
			t.Fatal("submitted ID or active address differs")
		}
		if data, err := os.ReadFile(ConfigAutosavePath); err != nil || !bytes.Equal(data, initial) {
			t.Fatalf("autosave differs from submitted configuration: %s (%v)", data, err)
		}
	}
	assertSubmitted()
	path := "/config/admin/listen"
	hash := etagHasher()
	if err := readConfig(path, hash); err != nil {
		t.Fatal(err)
	}
	match := fmt.Sprintf(`"%s %s"`, path, hex.EncodeToString(hash.Sum(nil)))
	if err := changeConfig(http.MethodPatch, path, []byte(`"127.0.0.1:1"`), match, false); err == nil || !bytes.Contains([]byte(err.Error()), []byte("managed address changed")) {
		t.Fatalf("authored If-Match did not reach transform rejection: %v", err)
	}
	assertSubmitted()
	runtimeListen = "127.0.0.1:12347"
	if err := Load(initial, false); err != nil {
		t.Fatal(err)
	}
	assertSubmitted()
}

func TestRuntimeConfigTransitionPublishesOnlySuccessfulChanges(t *testing.T) {
	t.Cleanup(func() { _ = Stop() })
	autosave := ConfigAutosavePath
	ConfigAutosavePath = filepath.Join(t.TempDir(), "autosave.json")
	t.Cleanup(func() { ConfigAutosavePath = autosave })
	runtimeConfig := []byte(`{"admin":{"disabled":true}}`)
	commits := 0
	remove, err := RegisterRuntimeConfigTransition(func(input []byte) ([]byte, func() error, error) {
		if bytes.Contains(input, []byte(`"initial"`)) {
			return runtimeConfig, nil, nil
		}
		effective := runtimeConfig
		if bytes.Contains(input, []byte(`"different-runtime"`)) {
			effective = []byte(`null`)
		}
		return effective, func() error {
			commits++
			if bytes.Contains(input, []byte(`"rejected"`)) {
				return fmt.Errorf("worker activation failed")
			}
			return nil
		}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(remove)
	if err := Load([]byte(`{"@id":"initial","admin":{"disabled":true}}`), true); err != nil {
		t.Fatal(err)
	}
	active := currentCtx.cfg
	accepted := []byte(`{"@id":"accepted","admin":{"disabled":true}}`)
	if err := Load(accepted, false); err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"rejected", "different-runtime"} {
		if err := Load([]byte(fmt.Sprintf(`{"@id":%q,"admin":{"disabled":true}}`, id)), false); err == nil {
			t.Fatal("accepted invalid transition", id)
		}
	}
	var view bytes.Buffer
	if err := readConfig("/config", &view); err != nil || !bytes.Equal(bytes.TrimSpace(view.Bytes()), accepted) {
		t.Fatal("public config changed after rejection", err, view.String())
	}
	if currentCtx.cfg != active || commits != 2 || rawCfgIndex["accepted"] != "/config" {
		t.Fatal("transition replaced in-process config, called the wrong commits, or lost the index")
	}
	if data, err := os.ReadFile(ConfigAutosavePath); err != nil || !bytes.Equal(data, accepted) {
		t.Fatal("rejected transition changed autosave", err, string(data))
	}
}

func TestConfigTransformMutationRollbackAndIndex(t *testing.T) {
	t.Cleanup(func() { _ = Stop() })
	initial := []byte(`{"admin":{"disabled":true},"logging":{"logs":{"default":{"level":"ERROR"}}}}`)
	if err := Load(initial, true); err != nil {
		t.Fatal(err)
	}
	var reject atomic.Bool
	remove, err := RegisterConfigTransform(func(input []byte) ([]byte, error) {
		if reject.Load() || bytes.Contains(input, []byte(`"reject"`)) {
			return nil, fmt.Errorf("test rejection")
		}
		var tree map[string]any
		if err := json.Unmarshal(input, &tree); err != nil {
			return nil, err
		}
		tree["@id"] = "transformed-root"
		return json.Marshal(tree)
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(remove)
	if _, err := RegisterConfigTransform(func(b []byte) ([]byte, error) { return b, nil }); err == nil {
		t.Fatal("second owner accepted")
	}
	if err := Load(initial, true); err != nil {
		t.Fatal(err)
	}
	before := bytes.Clone(rawCfgJSON)
	if rawCfgIndex["transformed-root"] != "/config" {
		t.Fatal("transformed IDs not indexed")
	}
	if err := changeConfig(http.MethodPatch, "/config/logging/logs/default/level", []byte(`"reject"`), "", false); err == nil {
		t.Fatal("unsafe partial mutation accepted")
	}
	var tree bytes.Buffer
	if err := readConfig("/config", &tree); err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(bytes.TrimSpace(tree.Bytes()), before) || !bytes.Equal(rawCfgJSON, before) || rawCfgIndex["transformed-root"] != "/config" {
		t.Fatal("rejected mutation changed committed tree or index")
	}
	// Even an otherwise unchanged request must validate backend state.
	reject.Store(true)
	if err := Load(before, false); err == nil {
		t.Fatal("unchanged load bypassed transform")
	}
	remove()
	remove()
	if err := Load(initial, true); err != nil {
		t.Fatalf("ordinary path after removal: %v", err)
	}
}

func TestConfigTransformConcurrentRemoval(t *testing.T) {
	t.Cleanup(func() { _ = Stop() })
	if _, err := RegisterConfigTransform(nil); err == nil {
		t.Fatal("nil transform accepted")
	}
	remove, err := RegisterConfigTransform(func(input []byte) ([]byte, error) { return input, nil })
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(remove)
	var workers sync.WaitGroup
	for i := 0; i < 8; i++ {
		workers.Add(1)
		go func() {
			defer workers.Done()
			if err := Load([]byte(`{"admin":{"disabled":true}}`), false); err != nil {
				t.Error(err)
			}
			remove()
		}()
	}
	workers.Wait()
	newOwner, err := RegisterConfigTransform(func(input []byte) ([]byte, error) { return input, nil })
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(newOwner)
	remove()
	if _, err := RegisterConfigTransform(func(input []byte) ([]byte, error) { return input, nil }); err == nil {
		t.Fatal("old removal removed the new owner")
	}
}
