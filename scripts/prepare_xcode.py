"""Discover the generated iOS application project and permit local networking."""
import json
from pathlib import Path
import plistlib
import subprocess
import sys

root=Path(__file__).resolve().parents[1]

def xcode_json(args):
    result=subprocess.run(['xcodebuild',*args],check=True,capture_output=True,text=True)
    try:return json.loads(result.stdout)
    except json.JSONDecodeError:
        # Xcode can occasionally prefix diagnostic lines to otherwise valid JSON.
        for start in range(len(result.stdout)):
            if result.stdout[start] not in '{[':continue
            try:return json.loads(result.stdout[start:])
            except json.JSONDecodeError:pass
        raise

projects=[p for p in (root/'build'/'noirpalace').rglob('*.xcodeproj') if p.is_dir()]
if len(projects)!=1:
    candidates=[p for p in projects if p.stem.replace(' ','').replace('_','').lower()=='noirpalace']
    if len(candidates)!=1:
        raise SystemExit('Could not uniquely identify the generated Xcode project: '+str(projects))
    projects=candidates
project=projects[0]
listing=xcode_json(['-project',str(project),'-list','-json'])['project']
schemes=listing.get('schemes',[])
scheme=next((x for x in schemes if x.replace(' ','').replace('_','').lower()=='noirpalace'),None)
if not scheme:
    if len(schemes)==1:scheme=schemes[0]
    else:raise SystemExit('Could not identify the application scheme: '+str(schemes))
settings=xcode_json(['-project',str(project),'-scheme',scheme,'-configuration','Release','-destination','generic/platform=iOS','CODE_SIGNING_ALLOWED=NO','-showBuildSettings','-json'])
settings=[entry['buildSettings'] for entry in settings if entry['buildSettings'].get('WRAPPER_EXTENSION')=='app']
if len(settings)!=1:raise SystemExit('Could not uniquely identify the actual iOS app target.')
b=settings[0]
info=b.get('INFOPLIST_FILE','')
if not info:raise SystemExit('Generated target has no Info.plist path; cannot configure local networking.')
plist=Path(info.replace('$(SRCROOT)',b['SRCROOT']).replace('$(PROJECT_DIR)',b['PROJECT_DIR']))
if not plist.is_absolute():plist=Path(b['PROJECT_DIR'])/plist
with plist.open('rb') as f:obj=plistlib.load(f)
ats=obj.setdefault('NSAppTransportSecurity',{})
ats['NSAllowsLocalNetworking']=True
# The server is loopback-only; do not allow arbitrary cleartext destinations.
ats.pop('NSAllowsArbitraryLoads',None)
with plist.open('wb') as f:plistlib.dump(obj,f)
# A simple two-line machine-readable file (paths/names originate in this project).
(root/'build'/'np-xcode-target.txt').write_text(str(project)+'\n'+scheme+'\n')
print('Prepared',project,'scheme:',scheme,'local networking:',plist)
