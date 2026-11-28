//go:build linux && native_http_research

package vpnruntime

import (
	"crypto/sha256"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"path/filepath"

	"golang.org/x/sys/unix"
)

type nativeHTTPTLS struct {
	protocol    string
	certificate string
	key         string
	digests     [2][sha256.Size]byte
}

func compileManagedNativeHTTP(data []byte, tlsAvailable, h2Available bool) ([]byte, []nativeHTTPRoute, error) {
	if tlsAvailable || h2Available {
		residual, routes, err := compileNativeHTTPS(data, tlsAvailable, h2Available)
		if err != nil || len(routes) != 0 {
			return residual, routes, err
		}
	}
	return compileNativeHTTP(data)
}

// Keep the general TLS app in Go. A single-protocol reverse proxy with one
// explicitly loaded certificate and no automation can move as a unit.
func compileNativeHTTPS(data []byte, tlsAvailable, h2Available bool) ([]byte, []nativeHTTPRoute, error) {
	root, err := decode(data)
	if err != nil {
		return nil, nil, err
	}
	apps := object(root["apps"])
	tlsApp := object(apps["tls"])
	manager := object(tlsApp["certificates"])
	loaders := array(manager["load_files"])
	http := object(apps["http"])
	servers := object(http["servers"])
	if !keysOnly(tlsApp, "certificates") || !keysOnly(manager, "load_files") ||
		len(loaders) != 1 || !keysOnly(http, "servers") || len(servers) != 1 {
		return data, nil, nil
	}
	loader := object(loaders[0])
	credentials := nativeHTTPTLS{certificate: text(loader["certificate"]), key: text(loader["key"])}
	if !keysOnly(loader, "certificate", "key") ||
		!filepath.IsAbs(credentials.certificate) || !filepath.IsAbs(credentials.key) {
		return data, nil, nil
	}
	for _, raw := range servers {
		server := object(raw)
		auto := object(server["automatic_https"])
		protocols := array(server["protocols"])
		policies := array(server["tls_connection_policies"])
		if !keysOnly(server, "listen", "routes", "automatic_https", "protocols", "tls_connection_policies") ||
			!keysOnly(auto, "disable") || auto["disable"] != true ||
			len(protocols) != 1 || len(policies) != 1 {
			return data, nil, nil
		}
		credentials.protocol = text(protocols[0])
		switch credentials.protocol {
		case "h1":
			if !tlsAvailable {
				return data, nil, nil
			}
		case "h2":
			if !h2Available {
				return data, nil, nil
			}
		default:
			return data, nil, nil
		}
		policy := object(policies[0])
		if !keysOnly(policy, "protocol_min", "protocol_max") ||
			policy["protocol_min"] != "tls1.3" || policy["protocol_max"] != "tls1.3" {
			return data, nil, nil
		}
		delete(server, "automatic_https")
		delete(server, "protocols")
		delete(server, "tls_connection_policies")
	}
	delete(apps, "tls")
	projected, err := json.Marshal(root)
	if err != nil {
		return nil, nil, err
	}
	residual, routes, err := compileNativeHTTPServers(projected, true)
	if err != nil {
		return nil, nil, err
	}
	if len(routes) != 1 || routes[0].static {
		return data, nil, nil
	}
	if credentials.protocol == "h2" {
		host, _, _ := net.SplitHostPort(routes[0].listen)
		addr, err := netip.ParseAddr(host)
		if err != nil || !addr.Is4() || routes[0].network == "tcp6" {
			return data, nil, nil
		}
	}
	certificate, key, err := credentials.read()
	if err != nil {
		return nil, nil, err
	}
	if _, err := tls.X509KeyPair(certificate, key); err != nil {
		return nil, nil, fmt.Errorf("native HTTPS certificate pair: %w", err)
	}
	credentials.digests = nativeTLSFingerprints(certificate, key)
	routes[0].tls = credentials
	return residual, routes, nil
}

func readNativeTLSFile(path string) ([]byte, error) {
	const limit = 2 << 20
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_CLOEXEC|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, fmt.Errorf("opening native HTTPS credential: %w", err)
	}
	file := os.NewFile(uintptr(fd), path)
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() > limit {
		return nil, fmt.Errorf("native HTTPS credential must be a regular file of at most %d bytes", limit)
	}
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil {
		return nil, err
	}
	if len(data) > limit {
		return nil, fmt.Errorf("native HTTPS credential exceeds %d bytes", limit)
	}
	return data, nil
}

func (t nativeHTTPTLS) read() ([]byte, []byte, error) {
	certificate, err := readNativeTLSFile(t.certificate)
	if err != nil {
		return nil, nil, err
	}
	key, err := readNativeTLSFile(t.key)
	return certificate, key, err
}

func nativeTLSFingerprints(certificate, key []byte) [2][sha256.Size]byte {
	return [2][sha256.Size]byte{sha256.Sum256(certificate), sha256.Sum256(key)}
}

func (t nativeHTTPTLS) snapshot() (*os.File, *os.File, error) {
	certificate, key, err := t.read()
	if err != nil {
		return nil, nil, err
	}
	if nativeTLSFingerprints(certificate, key) != t.digests {
		return nil, nil, fmt.Errorf("native HTTPS credentials changed while planning")
	}
	certFD, err := sealNativeTLSFile("bedolaga-tls-cert", certificate)
	if err != nil {
		return nil, nil, err
	}
	keyFD, err := sealNativeTLSFile("bedolaga-tls-key", key)
	if err != nil {
		certFD.Close()
		return nil, nil, err
	}
	return certFD, keyFD, nil
}

func sealNativeTLSFile(name string, contents []byte) (*os.File, error) {
	fd, err := unix.MemfdCreate(name, unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING)
	if err != nil {
		return nil, err
	}
	file := os.NewFile(uintptr(fd), name)
	if err := unix.Fchmod(fd, 0600); err != nil {
		file.Close()
		return nil, err
	}
	if _, err := file.Write(contents); err != nil {
		file.Close()
		return nil, err
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		file.Close()
		return nil, err
	}
	const seals = unix.F_SEAL_WRITE | unix.F_SEAL_GROW | unix.F_SEAL_SHRINK | unix.F_SEAL_SEAL
	if _, err := unix.FcntlInt(file.Fd(), unix.F_ADD_SEALS, seals); err != nil {
		file.Close()
		return nil, err
	}
	return file, nil
}
