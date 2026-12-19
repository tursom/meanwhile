//go:build (linux && !android) || (darwin && !ios) || windows

package session

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
)

// Store holds one key's exclusive lock across the entire read/modify/write cycle.
// The lock lives on a separate, stable file: Save replaces the JSON inode.
type Store struct {
	mu   sync.Mutex
	lock *os.File
	root os.FileInfo
	path string
}

var errUnsafePath = errors.New("workspace: unsafe path, ownership or permissions")

// Open never waits for another holder. Call Close even if no state was saved.
func Open(root, key string) (*Store, error) {
	if !filepath.IsAbs(root) || len(key) != 64 || strings.Trim(key, "0123456789abcdef") != "" {
		return nil, errors.New("workspace: expected an absolute directory and 64 lowercase hex digits")
	}
	root = filepath.Clean(root)
	info, err := workspaceDir(root, true)
	if err != nil {
		return nil, err
	}
	base := filepath.Join(root, key)
	lock, err := openPrivate(base+".lock", true)
	if err != nil {
		return nil, fmt.Errorf("workspace lock: %w", err)
	}
	s := &Store{lock: lock, root: info, path: base + ".json"}
	if err := s.check(); err != nil {
		lock.Close()
		return nil, err
	}
	return s, nil
}

// Walk from the top down so creating a missing directory never follows a link
// in an existing parent. Only the workspace itself must be private.
func workspaceDir(path string, private bool) (os.FileInfo, error) {
	parent := filepath.Dir(path)
	if parent != path {
		if _, err := workspaceDir(parent, false); err != nil {
			return nil, err
		}
	}
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) && parent != path {
		if err := mkdirPrivate(path); err != nil && !errors.Is(err, os.ErrExist) {
			return nil, err
		}
		if err := syncDir(parent); err != nil {
			return nil, err
		}
		info, err = os.Lstat(path)
	}
	if err != nil {
		return nil, err
	}
	return info, checkDir(path, info, private)
}

func openPrivate(path string, lock bool) (*os.File, error) {
	info, err := os.Lstat(path)
	if err == nil && !info.Mode().IsRegular() {
		return nil, errUnsafePath
	}
	if err != nil && !(lock && errors.Is(err, os.ErrNotExist)) {
		return nil, err
	}
	f, err := openWorkspaceFile(path, lock)
	if err != nil {
		return nil, err
	}
	if err := checkFile(f); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

func checkFile(f *os.File) error {
	info, err := f.Stat()
	if err != nil {
		return err
	}
	pathInfo, err := os.Lstat(f.Name())
	if err != nil || !info.Mode().IsRegular() || !os.SameFile(info, pathInfo) {
		return errUnsafePath
	}
	return checkPrivateFile(f, info)
}

func (s *Store) check() error {
	if s.lock == nil {
		return os.ErrClosed
	}
	dir := filepath.Dir(s.path)
	info, err := os.Lstat(dir)
	if err != nil || !os.SameFile(info, s.root) {
		return errUnsafePath
	}
	if err := checkDir(dir, info, true); err != nil {
		return err
	}
	return checkFile(s.lock)
}

// Load returns false, nil only for an absent state file. A malformed or
// inaccessible file must not be mistaken for a new workspace.
func (s *Store) Load(dst any) (bool, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.check(); err != nil {
		return false, err
	}
	f, err := openPrivate(s.path, false)
	if errors.Is(err, os.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	data, err := io.ReadAll(f)
	if err := errors.Join(err, f.Close()); err != nil {
		return false, err
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	if !json.Valid(data) {
		return false, errors.New("invalid session document")
	}
	if err := dec.Decode(dst); err != nil {
		return false, err
	}
	return true, nil
}

// Save replaces the whole document, including empty states. An error after
// replacement means the new document may already be visible but not durable.
func (s *Store) Save(src any) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.lock == nil {
		return os.ErrClosed
	}
	data, err := json.Marshal(src)
	if err != nil {
		return err
	}
	if err := s.check(); err != nil {
		return err
	}
	dir := filepath.Dir(s.path)
	tmp, err := os.CreateTemp(dir, ".workspace-*.tmp")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if err = checkFile(tmp); err == nil {
		_, err = tmp.Write(data)
	}
	if err == nil {
		err = tmp.Sync()
	}
	if err := errors.Join(err, tmp.Close()); err != nil {
		return err
	}
	old, err := openPrivate(s.path, false)
	if err == nil {
		err = old.Close()
	}
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if err := replaceFile(tmp.Name(), s.path); err != nil {
		return err
	}
	return syncDir(dir)
}

// Close releases the kernel lock without ever unlinking its file.
func (s *Store) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.lock == nil {
		return nil
	}
	err := s.lock.Close()
	s.lock = nil
	return err
}
