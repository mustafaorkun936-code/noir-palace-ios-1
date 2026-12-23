"""Check a real Xcode-built device IPA, its app binary, and bundled source."""
from pathlib import Path
import hashlib
import plistlib
import struct
import sys
import zipfile

ipa=Path(sys.argv[1])
source=Path(__file__).resolve().parents[1]/'src'/'noirpalace'
with zipfile.ZipFile(ipa) as z:
    if z.testzip() is not None:raise SystemExit('IPA CRC verification failed')
    names=z.namelist()
    plists=[n for n in names if n.startswith('Payload/') and n.endswith('.app/Info.plist') and n.count('/')==2]
    if len(plists)!=1:raise SystemExit('IPA must contain exactly one top-level application')
    info=plistlib.loads(z.read(plists[0]));prefix=plists[0].removesuffix('Info.plist')
    if info.get('CFBundlePackageType')!='APPL':raise SystemExit('Not an iOS application')
    if 'iPhoneOS' not in info.get('CFBundleSupportedPlatforms',[]):raise SystemExit('Not an iPhoneOS device build')
    if not info.get('NSAppTransportSecurity',{}).get('NSAllowsLocalNetworking'):raise SystemExit('Missing loopback permission')
    binary=z.read(prefix+info['CFBundleExecutable']);
    if binary[:4]!=b'\xcf\xfa\xed\xfe' or struct.unpack_from('<I',binary,4)[0]!=0x0100000c:raise SystemExit('Not a thin ARM64 Mach-O device executable')
    # Ensure no simulator binary is substituted for the device app.
    ncmds=struct.unpack_from('<I',binary,16)[0];offset=32;platforms=[]
    for _ in range(ncmds):
        cmd,size=struct.unpack_from('<II',binary,offset)
        if size<8 or offset+size>len(binary):raise SystemExit('Invalid Mach-O load command')
        if cmd==0x32 and size>=24:platforms.append(struct.unpack_from('<I',binary,offset+8)[0])
        offset+=size
    if 2 not in platforms:raise SystemExit('Mach-O does not declare the iOS device platform')
    for name in ('index.html','server.py','vip_engine.py','game_rules.py'):
        matches=[n for n in names if n.endswith('/noirpalace/'+name)]
        if not any(z.read(n)==(source/name).read_bytes() for n in matches):raise SystemExit('Original application resource missing or changed: '+name)
print('PASS: valid iPhoneOS ARM64 application archive; original local app and backend bundled.')
print('SHA256:',hashlib.sha256(ipa.read_bytes()).hexdigest())
