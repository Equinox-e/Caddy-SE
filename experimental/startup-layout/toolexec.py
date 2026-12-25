"""Go -toolexec wrapper: substitute only the linker, with a unique cache ID."""
from pathlib import Path
import hashlib
import os
import subprocess
import sys

linker, tool, *arguments = sys.argv[1:]
if Path(tool).name in ('link', 'link.exe'):
    if arguments == ['-V=full']:
        version = subprocess.check_output([linker, '-V=full'], text=True).strip()
        _, separator, release = version.partition(' version ')
        if not separator:
            raise ValueError('linker did not return a tool version')
        digest = hashlib.sha256(Path(linker).read_bytes()).hexdigest()
        print(f'link version {release} bedolaga-startup-layout-{digest}')
        sys.exit(0)
    tool = linker
if sys.platform == 'win32':
    # Windows execv can return to the Go driver before the child exits.
    sys.exit(subprocess.call([tool, *arguments]))
os.execv(tool, [tool, *arguments])
