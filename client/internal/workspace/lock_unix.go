//go:build (linux && !android) || (darwin && !ios)

package workspace

import (
	"os"
	"runtime"
	"syscall"
)

func mkdirPrivate(path string) error { return os.Mkdir(path, 0700) }

// macOS places the system temp directories under these root-owned aliases.
func systemDir(path string) string {
	if runtime.GOOS == "darwin" && (path == "/var" || path == "/tmp") {
		if target, err := os.Readlink(path); err == nil && target == "private"+path {
			return "/" + target
		}
	}
	return path
}

func checkDir(path string, info os.FileInfo, private bool) error {
	if !private && systemDir(path) != path {
		return nil
	}
	if !info.IsDir() {
		return errUnsafePath
	}
	uid := info.Sys().(*syscall.Stat_t).Uid
	owner := uid == uint32(os.Geteuid())
	if private {
		if !owner || info.Mode().Perm()&0077 != 0 {
			return errUnsafePath
		}
	} else if (!owner && uid != 0) || (info.Mode().Perm()&0022 != 0 && info.Mode()&os.ModeSticky == 0) {
		return errUnsafePath
	}
	return nil
}

func checkPrivateFile(_ *os.File, info os.FileInfo) error {
	stat := info.Sys().(*syscall.Stat_t)
	if stat.Uid != uint32(os.Geteuid()) || stat.Nlink != 1 || info.Mode().Perm()&0077 != 0 {
		return errUnsafePath
	}
	return nil
}

func openWorkspaceFile(path string, lock bool) (*os.File, error) {
	flags := syscall.O_NOFOLLOW | syscall.O_NONBLOCK
	if !lock {
		return os.OpenFile(path, flags|os.O_RDONLY, 0)
	}
	f, err := os.OpenFile(path, flags|os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	for {
		err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err != syscall.EINTR {
			break
		}
	}
	if err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}
