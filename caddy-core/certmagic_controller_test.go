// Copyright 2015 Matthew Holt and The Caddy Authors
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

//go:build native_http_controller

package caddy

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestCompactControllerRequiresFullBuildForStorageAndRemoteConfig(t *testing.T) {
	for _, tc := range []struct {
		config string
		want   string
	}{
		{"{}", ""},
		{"{\"storage\":{\"module\":\"file_system\"}}", "storage modules"},
		{"{\"admin\":{\"identity\":{}}}", "admin identity and remote administration"},
		{"{\"admin\":{\"remote\":{}}}", "admin identity and remote administration"},
		{"{\"admin\":{\"config\":{\"load\":{\"module\":\"http\"}}}}", "dynamic configuration loaders"},
	} {
		var cfg Config
		if err := json.Unmarshal([]byte(tc.config), &cfg); err != nil {
			t.Fatal(err)
		}
		err := prepareConfigStorage(Context{}, &cfg)
		if tc.want == "" {
			if err != nil {
				t.Errorf("prepareConfigStorage(%s): %v", tc.config, err)
			}
		} else if err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("prepareConfigStorage(%s): got %v, want %q", tc.config, err, tc.want)
		}
	}
}
