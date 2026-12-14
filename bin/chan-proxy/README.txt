chan-proxy override folder
==========================

Drop any `*.txt` file in here with one proxy per line. While this folder
exists and holds at least one non-empty `*.txt`, every `--proxy-file`
default (newguest, batch-newguest, etc.) uses the lines inside instead of
`bin/proxy.txt`.

Delete the folder (or empty it) and the tools fall straight back to
`bin/proxy.txt`. Delete `bin/proxy.txt` and chan-proxy takes over by
itself. Nothing else to toggle.

Accepted per line (all auto-normalised to `http://`):

    http://user:pass@host:port
    socks5://user:pass@host:port
    user:pass@host:port            <- nettify generator paste lands here
    host:port:user:pass            <- webshare download format
    host:port

Example nettify line (placeholder — substitute your own values):

    YOUR_USER:YOUR_PASS@eu.nettify.xyz:8080

Save it to e.g. `nettify.txt` in this folder. Done.

Note: `*.txt` in this folder is gitignored (credentials). Only the
`*.example` templates and this README ship in git.
