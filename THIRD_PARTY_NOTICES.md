# Third-party software

16Nøni is licensed under the GNU General Public License v3.0 (see `LICENSE`).
The Windows app (`16Noni.exe` and its installer) bundles the following software,
each under its own license:

| Component | License | Source |
|---|---|---|
| Python | PSF License | https://www.python.org |
| Tcl/Tk (tkinter) | Tcl/Tk License (BSD-style) | https://www.tcl.tk |
| NumPy | BSD-3-Clause (with parts under 0BSD, MIT, Zlib, CC0-1.0) | https://numpy.org |
| pedalboard | GPL-3.0 | https://github.com/spotify/pedalboard |
| JUCE (inside pedalboard) | GPL-3.0 | https://juce.com |
| VST3 SDK (inside pedalboard) | MIT | https://github.com/steinbergmedia/vst3sdk |
| LAME (MP3 encoder, inside pedalboard) | LGPL-2.0, used under GPL-3.0 | https://lame.sourceforge.io |
| libFLAC (FLAC codec, inside JUCE) | BSD-3-Clause | https://xiph.org/flac |
| python-sounddevice | MIT | https://github.com/spatialaudio/python-sounddevice |
| PortAudio (inside sounddevice) | MIT | https://www.portaudio.com |
| SoundCard | BSD-3-Clause | https://github.com/bastibe/SoundCard |
| CFFI | MIT-0 | https://cffi.readthedocs.io |
| PyInstaller bootloader | GPL-2.0-or-later with the bootloader exception | https://pyinstaller.org |
| Microsoft Visual C++ runtime | Microsoft redistributable license | https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist |

pedalboard (and JUCE inside it) is GPL-3.0, which is why 16Nøni is GPL-3.0 as well:
anyone may use, study, share and change the program, and copies or modified versions
they distribute must come with their source code under the same license.

VST is a registered trademark of Steinberg Media Technologies GmbH. ASIO is a trademark
of Steinberg Media Technologies GmbH. 16Nøni is not affiliated with Steinberg.
