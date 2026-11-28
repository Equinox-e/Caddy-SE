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
	"context"
	"errors"

	"go.uber.org/zap"
)

type storageBackend struct{}
type identityIssuers struct{}

func prepareConfigStorage(_ Context, cfg *Config) error {
	if cfg.StorageRaw != nil {
		return errors.New("storage modules require the full Caddy executable")
	}
	if cfg.Admin == nil {
		return nil
	}
	if cfg.Admin.Identity != nil || cfg.Admin.Remote != nil {
		return errors.New("admin identity and remote administration require the full Caddy executable")
	}
	if cfg.Admin.Config != nil && cfg.Admin.Config.LoadRaw != nil {
		return errors.New("dynamic configuration loaders require the full Caddy executable")
	}
	return nil
}

func restoreConfigStorage(_ *Config)                       {}
func cleanUpStorageLocks(_ context.Context, _ *zap.Logger) {}

func setupRemoteAdmin(_ Context, _ *Config) error { return nil }
