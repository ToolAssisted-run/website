"""Shared filename extension rosters for run attachments.

Kept free of environment-variable side effects so both `settings.py` (archivist
service) and `markup.py` (notes renderer / static site generator) can import
them from one source of truth.
"""

ATTACH_EXTS = {
    # Text documentation & configuration
    '.txt', '.md', '.ini', '.cfg', '.conf', '.toml', '.json', '.yaml',
    '.yml', '.xml', '.sync', '.properties', '.htm', '.html',
    # Scripts, solvers & automation
    '.lua', '.py', '.asm', '.cs', '.sh', '.bat', '.ps1', '.ahk',
    '.js', '.ts', '.pl', '.c', '.cpp', '.h', '.java', '.tcl',
    '.rb', '.vbs', '.avs',
    # Memory watch, symbols & debugging
    '.wch', '.watch', '.sym', '.map', '.dbg', '.nl', '.bpt', '.gdb', '.lst',
    # Cheats & emulator layout configs
    '.cht', '.clt', '.pat', '.uae', '.lay',
    # Subtitles & commentary tracks
    '.srt', '.ass', '.ssa', '.ytt',
    # Data logs & source diffs
    '.csv', '.log', '.diff', '.patch',
}

# Save files and memory cards, attached as they are (binary).
SAVE_EXTS = {
    '.ps2', '.mcd', '.mcr', '.mc', '.sav', '.srm', '.eep', '.sra',
    '.fla', '.gci', '.raw', '.dsv',
}

SAVE_ARCHIVE_EXTS = {'.zip'}
