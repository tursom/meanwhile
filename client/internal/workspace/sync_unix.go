//go:build (linux && !android) || (darwin && !ios)

package workspace

import (
	"errors"
	"os"
	"syscall"
)

func replaceFile(tmp, path string) error { return os.Rename(tmp, path) }

func syncDir(path string) error {
	d, err := os.OpenFile(systemDir(path), os.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return err
	}
	return errors.Join(d.Sync(), d.Close())
}
