"""Set hard resource ceilings before executing a descriptor-pinned tool."""

import os
import resource
import sys


def main():
    binary, guard, ready, channel, cpu, memory, output = map(int, sys.argv[1:8])
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        os._exit(125)
    try:
        for resource_id, value in (
            (resource.RLIMIT_AS, memory),
            (resource.RLIMIT_CPU, cpu),
            (resource.RLIMIT_FSIZE, output),
            (resource.RLIMIT_CORE, 0),
            (resource.RLIMIT_NOFILE, 64),
        ):
            resource.setrlimit(resource_id, (value, value))
        os.set_inheritable(binary, False)
        os.execve(
            binary,
            sys.argv[8:],
            {
                "LC_ALL": "C",
                "LANG": "C",
                "PATH": "/nonexistent",
                "HOME": "/nonexistent",
                "LD_PRELOAD": f"/proc/self/fd/{guard}",
                "VJSTV_LOCKDOWN_FD": str(guard),
                "VJSTV_READY_FD": str(ready),
                "VJSTV_MEDIA_CHANNEL": str(channel),
                "AV_LOG_FORCE_NOCOLOR": "1",
            },
        )
    except (OSError, ValueError):
        os._exit(125)


if __name__ == "__main__":
    main()
