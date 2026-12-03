#!/usr/bin/env python3

"""Script to apply settings from a stripped-down settings file."""

import os
import re

def apply_server_settings():
    """Apply the server settings from a data file."""
    with open(os.path.expanduser("~/scratch/server-settings")) as settings_stream:
        settings = {(s := line.strip().split('='))[0]: s[1] for line in settings_stream}
    with open(".env.example") as instream, open(".env", 'w') as outstream:
        for line in instream:
            if (m := re.match("^([A-_Z]+)=.+", line)):
                name = m.group(1)
                outstream.write(f"{name}={settings[name]}\n")
            else:
                outstream.write(line)

if __name__ == "__main__":
    apply_server_settings()
