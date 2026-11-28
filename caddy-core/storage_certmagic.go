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

//go:build !native_http_controller

package caddy

import (
	"context"
	"fmt"

	"github.com/caddyserver/certmagic"
	"go.uber.org/zap"
)

type storageBackend = certmagic.Storage

// StorageConverter is a type that can convert itself
// to a valid, usable certmagic.Storage value. (The
// value might be short-lived.) This interface allows
// us to adapt any CertMagic storage implementation
// into a consistent API for Caddy configuration.
type StorageConverter interface {
	CertMagicStorage() (certmagic.Storage, error)
}

// DefaultStorage is Caddy's default storage module.
var DefaultStorage = &certmagic.FileStorage{Path: AppDataDir()}

// Storage returns the configured Caddy storage implementation.
func (ctx Context) Storage() certmagic.Storage {
	return ctx.cfg.storage
}

func prepareConfigStorage(ctx Context, newCfg *Config) error {
	if newCfg.StorageRaw != nil {
		val, err := ctx.LoadModule(newCfg, "StorageRaw")
		if err != nil {
			return fmt.Errorf("loading storage module: %v", err)
		}
		stor, err := val.(StorageConverter).CertMagicStorage()
		if err != nil {
			return fmt.Errorf("creating storage value: %v", err)
		}
		newCfg.storage = stor
	}

	if newCfg.storage == nil {
		newCfg.storage = DefaultStorage
	}
	certmagic.Default.Storage = newCfg.storage

	return nil
}

func restoreConfigStorage(cfg *Config) {
	if cfg != nil {
		certmagic.Default.Storage = cfg.storage
	}
}

func cleanUpStorageLocks(ctx context.Context, logger *zap.Logger) {
	certmagic.CleanUpOwnLocks(ctx, logger)
}
