"""Generate WiX 4 authoring from a matching, trusted extracted release + ZIP.
Build the resulting .wxs separately on a native Windows build runner using the verified input directory as its bind path.
Does not sign, install or publish anything.
"""
import argparse
import hashlib
from pathlib import Path, PureWindowsPath
import re
import stat
from release_set import check_binary
from windows_release_zip import check_zip_directory, check_member_name, check_member_tree, MAX_ARCHIVE, MAX_TAR, MAX_ENTRIES
import uuid
from zipfile import ZipFile
from xml.etree import ElementTree as X

def ident(prefix, value):
    # On Windows a case-only path rename retains the same component GUID.
    # Keep IDs and the HKCU key-path value stable for that identity as well.
    return prefix + hashlib.sha256(value.casefold().encode()).hexdigest()[:32]

def guid(value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'https://github.com/unindexed0/Plain/msi/' + value))

def generate(archive, root, dest, version, arch, trusted_sha):
    parts = version.split('.')
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version) or any(int(n)>lim for n,lim in zip(parts,[255,255,65535])):
        raise ValueError('expected numeric MSI release version')
    triplet={'x64':'x86_64','arm64':'aarch64'}[arch]
    prefix='plain-v'+version+'-'+triplet+'-windows/'
    if not re.fullmatch(r"[0-9a-f]{64}", trusted_sha):
        raise ValueError("independent trusted digest is required")
    sidecar=archive.with_suffix(".zip.sha256")
    if archive.name != prefix[:-1]+".zip" or archive.is_symlink() or not archive.is_file() or archive.stat().st_size > MAX_ARCHIVE:
        raise ValueError("invalid release ZIP")
    if sidecar.is_symlink() or not sidecar.is_file() or sidecar.stat().st_size>4096:
        raise ValueError("invalid ZIP sidecar")
    record=sidecar.read_text(encoding="ascii").strip().split()
    if len(record)!=2 or not re.fullmatch(r"[a-fA-F0-9]{64}", record[0]) or record[1] not in (archive.name,"*"+archive.name):
        raise ValueError("invalid ZIP SHA-256 record")
    if root.is_symlink() or not root.is_dir() or any(p.is_symlink() for p in root.absolute().parents):
        raise ValueError("invalid stage directory")
    if dest.resolve().is_relative_to(root.resolve()):
        raise ValueError("destination must be outside stage")
    doc=X.Element('Wix',xmlns='http://wixtoolset.org/schemas/v4/wxs')
    add=X.SubElement
    pkg=add(doc,'Package',Name='Plain ('+arch+')',Manufacturer='Plain',Version=version,Scope='perUser',UpgradeCode=guid(arch),InstallerVersion='500')
    add(pkg,'MajorUpgrade',DowngradeErrorMessage='A newer version of Plain is installed.',Schedule='afterInstallInitialize')
    add(pkg,'MediaTemplate',EmbedCab='yes')
    app=add(pkg,'StandardDirectory',Id='LocalAppDataFolder')
    base=add(app,'Directory',Id='PLAINROOT',Name='Plain')
    dirs={'':add(base,'Directory',Id='INSTALLDIR',Name=arch)}
    feature=add(pkg,'Feature',Id='Plain',Title='Plain')
    seen=set()
    expected_files=set()
    expected_dirs=set()
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=record[0].lower() or record[0].lower()!=trusted_sha:
            raise ValueError("ZIP checksum mismatch")
        stream.seek(0)
        with ZipFile(stream) as z:
            infos=z.infolist()
            if len(infos)>MAX_ENTRIES or sum(i.file_size for i in infos)>MAX_TAR:
                raise ValueError("ZIP limits exceeded")
            entries=[]
            for info in infos:
                name=info.filename.removesuffix("/") if info.is_dir() else info.filename
                check_member_name(name,prefix[:-1],True)
                mode=stat.S_IFMT(info.external_attr>>16)
                if name.casefold() in seen or mode not in (0,stat.S_IFDIR if info.is_dir() else stat.S_IFREG) or info.orig_filename!=info.filename or info.flag_bits & 1:
                    raise ValueError("unsupported ZIP member "+name)
                if info.is_dir(): check_zip_directory(z, info)
                seen.add(name.casefold())
                entries.append((name,info.is_dir()))
                path=name[len(prefix):]
                if path:
                    if info.is_dir(): expected_dirs.add(path)
                    else: expected_files.add(path)
                    expected_dirs.update(str(p) for p in Path(path).parents if str(p)!=".")
            check_member_tree(entries)
            required=("bin/plain.exe","lib/plain/zig/zig.exe","lib/plain/gc/lib/libgc.a")
            if any(p not in expected_files or not z.getinfo(prefix+p).file_size for p in required):
                raise ValueError("missing required executable/runtime")
            for member in required[:2]:
                with z.open(prefix+member) as binary:
                    check_binary(binary, triplet+"-windows")
            actual_files=set(); actual_dirs=set()
            for p in root.rglob("*"):
                if p.is_symlink(): raise ValueError("stage contains symlink")
                relative=p.relative_to(root).as_posix()
                if p.is_dir(): actual_dirs.add(relative)
                elif p.is_file(): actual_files.add(relative)
                else: raise ValueError("stage contains special file")
            if actual_files!=expected_files or actual_dirs!=expected_dirs:
                raise ValueError("stage does not exactly match ZIP")
            for info in sorted(infos,key=lambda i:i.filename):
                if not info.filename.startswith(prefix): raise ValueError('unexpected release root')
                if info.is_dir(): continue
                path=info.filename[len(prefix):]; segments=path.split('/')
                src=(root/path).resolve()
                if not src.is_relative_to(root.resolve()) or not src.is_file() or src.stat().st_size!=info.file_size: raise ValueError('missing or invalid staged file '+path)
                with src.open('rb') as f, z.open(info) as a:
                    if hashlib.file_digest(f,'sha256').digest()!=hashlib.file_digest(a,'sha256').digest(): raise ValueError('stage file differs: '+path)
                parent=''
                for s in segments[:-1]:
                    key=(parent+'/'+s).lstrip('/')
                    if key not in dirs: dirs[key]=add(dirs[parent],'Directory',Id=ident('D',key),Name=s)
                    parent=key
                cid=ident('C',path)
                comp=add(dirs[parent],'Component',Id=cid,Guid=guid(arch+'/'+path.casefold()))
                add(comp,'File',Id=ident('F',path),Source=str(PureWindowsPath(path)),Name=segments[-1])
                add(comp,'RegistryValue',Root='HKCU',Key='Software\\Plain\\Installer\\'+arch,Name=cid,Type='integer',Value='1',KeyPath='yes')
                if path=='bin/plain.exe': add(comp,'Environment',Id='PlainPath',Name='PATH',Value='[INSTALLDIR]bin',Action='set',Part='last',Permanent='no',System='no')
                add(feature,'ComponentRef',Id=cid)
    with dest.open('xb') as out:
        X.ElementTree(doc).write(out,encoding='utf-8',xml_declaration=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('archive','root','dest'): p.add_argument(arg,type=Path)
    p.add_argument('version'); p.add_argument('arch',choices=['x64','arm64'])
    p.add_argument('--trusted-sha256', dest='trusted_sha', required=True)
    generate(**vars(p.parse_args()))
