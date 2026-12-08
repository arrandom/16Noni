# Security

## Reporting a problem
Please report security problems privately through GitHub: **Security → Report a
vulnerability** on this repository (not in a public issue). You'll get an answer as soon
as possible; once a fix is released the report can be made public.

## What 16Nøni does and doesn't do
- It has **no network features**: it opens no ports, runs no server and sends nothing over
  the internet. There is nothing to attack remotely.
- It reads files you open: sessions (`.16n`), presets (`.16np`) and WAV files.
- It loads **VST3 plug-ins**, which are programs: a plug-in runs with your permissions,
  like any app you install. Only use plug-ins from sources you trust.

## Files from other people
A session or preset names the plug-ins it uses. 16Nøni loads, without asking, only
plug-ins inside the standard VST3 folders and those you picked yourself. If a file names a
plug-in anywhere else (a download folder, a network share…), you are asked first, and
nothing is loaded if you say no. Network paths are not even looked up before that.

A session's audio is read only from inside the session's own folder, and every value in
the file is checked and kept in its normal range.

## Downloads
Releases are built by GitHub Actions from the tagged source (see
`.github/workflows/build.yml`), with the actions pinned to exact versions. Each release
lists the SHA-256 checksum of its files in `SHA256SUMS.txt`; to check a download:

```
certutil -hashfile 16Noni-0.1.0-setup.exe SHA256
```

The installer is not signed with a paid certificate, so Windows SmartScreen warns about it.
