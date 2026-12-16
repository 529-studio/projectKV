package storage

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// LocalStorage implements the Storage interface for the local filesystem.
//
// All file operations are performed through an *os.Root, which constrains every
// lookup to the storage root at the kernel level: even if a caller-supplied key
// contained a traversal sequence or named a symlink pointing outside the tree,
// the operation would fail instead of escaping the root. The resolve() helper
// remains as a first-line sanitizer that maps caller keys to slash-separated
// root-relative names and rejects anything ambiguous up front (Issue #663).
type LocalStorage struct {
	root string
	fs   *os.Root
}

// NewLocalStorage creates a new LocalStorage rooted at the specified directory.
// The root directory will be created if it does not already exist.
func NewLocalStorage(root string) (*LocalStorage, error) {
	trimmed := strings.TrimSpace(root)
	if trimmed == "" {
		return nil, errors.New("storage: root directory cannot be empty")
	}

	cleanRoot := filepath.Clean(trimmed)
	absRoot, err := filepath.Abs(cleanRoot)
	if err != nil {
		return nil, fmt.Errorf("storage: failed to resolve root path: %w", err)
	}

	if err := os.MkdirAll(absRoot, 0755); err != nil {
		return nil, fmt.Errorf("storage: failed to create root directory: %w", err)
	}

	fsRoot, err := os.OpenRoot(absRoot)
	if err != nil {
		return nil, fmt.Errorf("storage: failed to open storage root: %w", err)
	}

	return &LocalStorage{root: absRoot, fs: fsRoot}, nil
}

// Close releases the root file descriptor backing the storage.
func (s *LocalStorage) Close() error {
	if s.fs == nil {
		return nil
	}
	return s.fs.Close()
}

// resolve sanitizes input path and validates against path traversal outside root.
// It returns a slash-separated, root-relative name suitable for os.Root methods.
func (s *LocalStorage) resolve(relPath string) (string, error) {
	trimmed := strings.TrimSpace(relPath)
	if trimmed == "" || strings.ContainsRune(trimmed, 0) {
		return "", ErrInvalidPath
	}

	// Reject absolute paths attempting to bypass the storage root
	if filepath.IsAbs(trimmed) || strings.HasPrefix(trimmed, "/") || strings.HasPrefix(trimmed, "\\") || strings.Contains(trimmed, ":") {
		return "", ErrInvalidPath
	}

	cleaned := path.Clean(filepath.ToSlash(trimmed))
	if cleaned == "." || cleaned == ".." || strings.HasPrefix(cleaned, "../") || strings.Contains(cleaned, "/../") {
		return "", ErrInvalidPath
	}
	if strings.HasPrefix(cleaned, "...") || strings.Contains(cleaned, "/...") || strings.HasSuffix(cleaned, "/...") {
		return "", ErrInvalidPath
	}

	return cleaned, nil
}

// Put writes data from the reader to the specified path atomically using a temporary file.
func (s *LocalStorage) Put(ctx context.Context, path string, data io.Reader) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	target, err := s.resolve(path)
	if err != nil {
		return err
	}

	dir := posixDir(target)
	if err := s.fs.MkdirAll(dir, 0755); err != nil {
		return fmt.Errorf("storage: failed to create directory: %w", err)
	}

	// Create temp file inside the root via os.Root (never via an absolute
	// path) so the temp-file creation sink is itself containment-enforced.
	// The random suffix avoids collisions between concurrent writers.
	tmpName := fmt.Sprintf(".tmp.%s.%s", filepath.Base(target), randomSuffix())
	tmpRel := tmpName
	if dir != "." {
		tmpRel = dir + "/" + tmpName
	}
	tmpFile, err := s.fs.OpenFile(tmpRel, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return fmt.Errorf("storage: failed to create temp file: %w", err)
	}

	// Ensure cleanup in case of failure before successful rename
	committed := false
	defer func() {
		if !committed {
			_ = tmpFile.Close()
			_ = s.fs.Remove(tmpRel)
		}
	}()

	if _, err := io.Copy(tmpFile, data); err != nil {
		return fmt.Errorf("storage: write failed: %w", err)
	}

	if err := tmpFile.Sync(); err != nil {
		return fmt.Errorf("storage: sync failed: %w", err)
	}

	if err := tmpFile.Close(); err != nil {
		return fmt.Errorf("storage: close failed: %w", err)
	}

	if err := ctx.Err(); err != nil {
		return err
	}

	if err := s.fs.Rename(tmpRel, target); err != nil {
		return fmt.Errorf("storage: atomic rename failed: %w", err)
	}

	committed = true
	return nil
}

// Get opens the object at path for reading. Caller is responsible for closing the returned ReadCloser.
func (s *LocalStorage) Get(ctx context.Context, path string) (io.ReadCloser, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	target, err := s.resolve(path)
	if err != nil {
		return nil, err
	}

	fi, err := s.fs.Stat(target)
	if err != nil {
		if os.IsNotExist(err) || isEscapeErr(err) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	if fi.IsDir() {
		return nil, ErrNotFound
	}

	f, err := s.fs.Open(target)
	if err != nil {
		if os.IsNotExist(err) || isEscapeErr(err) {
			return nil, ErrNotFound
		}
		return nil, err
	}

	return f, nil
}

// Delete removes the object at path. Returns ErrNotFound if the object does not exist.
func (s *LocalStorage) Delete(ctx context.Context, path string) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	target, err := s.resolve(path)
	if err != nil {
		return err
	}

	err = s.fs.Remove(target)
	if err != nil {
		if os.IsNotExist(err) || isEscapeErr(err) {
			return ErrNotFound
		}
		return err
	}

	return nil
}

// Exists checks if the object at path exists and is a regular file.
func (s *LocalStorage) Exists(ctx context.Context, path string) (bool, error) {
	if err := ctx.Err(); err != nil {
		return false, err
	}

	target, err := s.resolve(path)
	if err != nil {
		return false, err
	}

	fi, err := s.fs.Stat(target)
	if err == nil {
		return !fi.IsDir(), nil
	}
	if os.IsNotExist(err) || isEscapeErr(err) {
		return false, nil
	}
	return false, err
}

// List returns all stored items whose keys match the given prefix.
func (s *LocalStorage) List(ctx context.Context, prefix string) ([]Item, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	trimmed, err := s.resolvePrefix(prefix)
	if err != nil {
		return nil, err
	}

	normalizedPrefix := trimmed

	var items []Item
	err = s.walkRoot(func(p string, d os.DirEntry, err error) error {
		if err != nil {
			if os.IsNotExist(err) {
				return nil
			}
			return err
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if d.IsDir() {
			return nil
		}
		if strings.HasPrefix(d.Name(), ".tmp.") {
			return nil
		}

		key := p
		if normalizedPrefix == "" || strings.HasPrefix(key, normalizedPrefix) {
			info, err := d.Info()
			if err != nil {
				return err
			}
			items = append(items, Item{
				Key:          key,
				Size:         info.Size(),
				LastModified: info.ModTime(),
			})
		}
		return nil
	})

	if err != nil {
		return nil, err
	}

	if items == nil {
		items = []Item{}
	}
	return items, nil
}

// ListDirectories returns top-level directory names or prefixes matching the given prefix without recursing.
func (s *LocalStorage) ListDirectories(ctx context.Context, prefix string) ([]string, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	cleaned, err := s.resolvePrefix(prefix)
	if err != nil {
		return nil, err
	}

	target := "."
	if cleaned != "" {
		target = cleaned
	}

	entries, err := s.readDirEntries(target)
	if err != nil {
		if os.IsNotExist(err) {
			return []string{}, nil
		}
		return nil, fmt.Errorf("storage: failed to read directory: %w", err)
	}

	var dirs []string
	for _, entry := range entries {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		if !entry.IsDir() {
			continue
		}
		name := entry.Name()
		if strings.HasPrefix(name, ".tmp.") {
			continue
		}
		rel := name
		if cleaned != "" {
			rel = cleaned + "/" + name
		}
		dirs = append(dirs, rel)
	}

	if dirs == nil {
		dirs = []string{}
	}
	sort.Strings(dirs)
	return dirs, nil
}

// resolvePrefix sanitizes a List/ListDirectories prefix. Unlike object keys, a
// prefix may legitimately end mid-segment, so it only rejects absolute paths,
// NUL bytes, and traversal components rather than mapping through path.Clean.
func (s *LocalStorage) resolvePrefix(prefix string) (string, error) {
	trimmed := strings.TrimSpace(prefix)
	if trimmed == "" {
		return "", nil
	}
	if strings.ContainsRune(trimmed, 0) || filepath.IsAbs(trimmed) || strings.HasPrefix(trimmed, "/") || strings.HasPrefix(trimmed, "\\") || strings.Contains(trimmed, ":") {
		return "", ErrInvalidPath
	}

	slash := filepath.ToSlash(trimmed)
	if slash == "." {
		return "", nil
	}
	if slash == ".." || strings.HasPrefix(slash, "../") || strings.Contains(slash, "/../") || strings.HasSuffix(slash, "/..") {
		return "", ErrInvalidPath
	}

	return slash, nil
}

// walkRoot walks the storage root via the containment-enforcing *os.Root,
// yielding slash-separated root-relative paths. It uses Root-relative ReadDir
// recursion instead of filepath.WalkDir so no operation can address a path
// outside root.
func (s *LocalStorage) walkRoot(fn func(p string, d os.DirEntry, err error) error) error {
	var walk func(dir string) error
	walk = func(dir string) error {
		entries, err := s.readDirEntries(dir)
		if err != nil {
			if os.IsNotExist(err) {
				return nil
			}
			return err
		}
		for _, entry := range entries {
			name := entry.Name()
			child := name
			if dir != "." {
				child = dir + "/" + name
			}
			if entry.IsDir() {
				if err := walk(child); err != nil {
					return err
				}
				continue
			}
			if err := fn(child, entry, nil); err != nil {
				return err
			}
		}
		return nil
	}
	return walk(".")
}

// readDirEntries lists dir (root-relative) via the *os.Root and returns
// entries sorted by filename, mirroring os.ReadDir semantics.
func (s *LocalStorage) readDirEntries(dir string) ([]os.DirEntry, error) {
	d, err := s.fs.Open(dir)
	if err != nil {
		return nil, err
	}
	defer d.Close()
	entries, err := d.ReadDir(-1)
	if err != nil {
		return nil, err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i].Name() < entries[j].Name() })
	return entries, nil
}

// posixDir returns the directory portion of a slash-separated root-relative
// name, or "." when the name has no directory component.
func posixDir(name string) string {
	if i := strings.LastIndexByte(name, '/'); i >= 0 {
		if i == 0 {
			return "/"
		}
		return name[:i]
	}
	return "."
}

// randomSuffix returns a cryptographically random, filesystem-safe hex string
// used to disambiguate concurrent temp-file writes within the storage root.
func randomSuffix() string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		// Fall back to a timestamp-derived suffix; collisions are cleaned up
		// by the deferred Remove and the .tmp. exclusion in List.
		return strconv.FormatInt(time.Now().UnixNano(), 36)
	}
	return hex.EncodeToString(b[:])
}

// isEscapeErr reports whether err is an *os.Root containment violation (a path
// or symlink escaping the storage root). Such errors are collapsed to
// ErrNotFound by read/delete paths so callers cannot probe for files outside
// the root via error oracle.
func isEscapeErr(err error) bool {
	return err != nil && strings.Contains(err.Error(), "escapes from parent")
}
