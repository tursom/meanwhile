package workspace

import (
	"os"
	"path/filepath"
	"syscall"
	"unsafe"
)

func openWorkspaceFile(path string, lock bool) (*os.File, error) {
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return nil, err
	}
	access, share, create := uint32(syscall.GENERIC_READ), uint32(syscall.FILE_SHARE_READ), uint32(syscall.OPEN_EXISTING)
	if lock {
		// No sharing, including delete: the kernel releases this on process exit.
		access |= syscall.GENERIC_WRITE
		share, create = 0, syscall.OPEN_ALWAYS
	}
	h, err := syscall.CreateFile(p, access, share, nil, create, syscall.FILE_FLAG_OPEN_REPARSE_POINT, 0)
	if err != nil {
		return nil, err
	}
	return os.NewFile(uintptr(h), path), nil
}

func checkDir(path string, info os.FileInfo, private bool) error {
	if len(filepath.VolumeName(path)) != 2 || !info.IsDir() ||
		info.Sys().(*syscall.Win32FileAttributeData).FileAttributes&syscall.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
		return errUnsafePath
	}
	if !private {
		return nil
	}
	dir, err := os.Open(path)
	if err != nil {
		return err
	}
	defer dir.Close()
	return checkACL(syscall.Handle(dir.Fd()))
}

func checkPrivateFile(f *os.File, _ os.FileInfo) error {
	h := syscall.Handle(f.Fd())
	var info syscall.ByHandleFileInformation
	if err := syscall.GetFileInformationByHandle(h, &info); err != nil {
		return err
	}
	if info.NumberOfLinks != 1 || info.FileAttributes&syscall.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
		return errUnsafePath
	}
	return checkACL(h)
}

var (
	advapi          = syscall.NewLazyDLL("advapi32.dll")
	parseSD         = advapi.NewProc("ConvertStringSecurityDescriptorToSecurityDescriptorW")
	getSecurityInfo = advapi.NewProc("GetSecurityInfo")
	getAce          = advapi.NewProc("GetAce")
)

func userSID() (string, error) {
	token, err := syscall.OpenCurrentProcessToken()
	if err != nil {
		return "", err
	}
	defer token.Close()
	user, err := token.GetTokenUser()
	if err != nil {
		return "", err
	}
	return user.User.Sid.String()
}

// Unix permission bits do not limit access on Windows. Protect the directory
// from parent ACL inheritance and give its children the same user-only ACL.
func mkdirPrivate(path string) error {
	sid, err := userSID()
	if err != nil {
		return err
	}
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return err
	}
	sddl, err := syscall.UTF16PtrFromString("O:" + sid + "D:P(A;OICI;FA;;;" + sid + ")")
	if err != nil {
		return err
	}
	var sa syscall.SecurityAttributes
	sa.Length = uint32(unsafe.Sizeof(sa))
	ok, _, err := parseSD.Call(uintptr(unsafe.Pointer(sddl)), 1, uintptr(unsafe.Pointer(&sa.SecurityDescriptor)), 0)
	if ok == 0 {
		return err
	}
	defer syscall.LocalFree(syscall.Handle(sa.SecurityDescriptor))
	return syscall.CreateDirectory(p, &sa)
}

// Layouts of the Win32 ACL header and ACCESS_ALLOWED_ACE prefix.
type aclHeader struct {
	revision, reserved   byte
	size, count, padding uint16
}

type accessACE struct {
	kind, flags    byte
	size           uint16
	mask, sidStart uint32
}

func checkACL(h syscall.Handle) error {
	user, err := userSID()
	if err != nil {
		return err
	}
	var owner *syscall.SID
	var acl *aclHeader
	var sd syscall.Handle
	const seFileObject, ownerAndDACL = 1, 0x1 | 0x4
	code, _, _ := getSecurityInfo.Call(uintptr(h), seFileObject, ownerAndDACL,
		uintptr(unsafe.Pointer(&owner)), 0, uintptr(unsafe.Pointer(&acl)), 0, uintptr(unsafe.Pointer(&sd)))
	if code != 0 {
		return syscall.Errno(code)
	}
	defer syscall.LocalFree(sd)
	if owner == nil || acl == nil {
		return errUnsafePath
	}
	// SYSTEM and local Administrators are trusted on a private Windows profile.
	trusted := func(sid *syscall.SID) bool {
		s, err := sid.String()
		return err == nil && (s == user || s == "S-1-5-18" || s == "S-1-5-32-544")
	}
	if !trusted(owner) {
		return errUnsafePath
	}
	for i := uint16(0); i < acl.count; i++ {
		var ace *accessACE
		ok, _, err := getAce.Call(uintptr(unsafe.Pointer(acl)), uintptr(i), uintptr(unsafe.Pointer(&ace)))
		if ok == 0 {
			return err
		}
		if ace.kind == 1 { // ACCESS_DENIED_ACE
			continue
		}
		if ace.kind != 0 || !trusted((*syscall.SID)(unsafe.Pointer(&ace.sidStart))) {
			return errUnsafePath
		}
	}
	return nil
}
