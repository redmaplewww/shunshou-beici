param([string]$OutputDirectory = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $stage = Join-Path $PSScriptRoot '..\..\work\package'
    New-Item -Path $stage -ItemType Directory -Force | Out-Null
    $stage = (Resolve-Path $stage).Path
    python -B -c "from PySide6.QtWidgets import QApplication;from PySide6.QtGui import QIcon;import sys;qt=QApplication([]);assert QIcon('mark.svg').pixmap(128,128).save(sys.argv[1],'ICO')" (Join-Path $stage 'word.ico')
    if ($LASTEXITCODE) { throw 'Icon creation failed' }
    python -B -c "from comtypes.client import GetModule; GetModule('UIAutomationCore.dll')"
    if ($LASTEXITCODE) { throw 'UI Automation bindings missing' }
    $name = "$([char]0x987a)$([char]0x624b)$([char]0x80cc)$([char]0x8bcd)"
    $options = @('--noconfirm','--onefile','--windowed','--noupx','--name',$name,
       '--icon',(Join-Path $stage 'word.ico'),'--specpath',$stage,'--workpath',$stage,'--distpath',$OutputDirectory,
       '--hidden-import','PySide6.QtSvg','--hidden-import','comtypes.gen.UIAutomationClient',
       '--hidden-import','sudachidict_core','--hidden-import','edge_tts','--collect-data','sudachipy','--collect-data','sudachidict_core','--collect-data','certifi',
       '--copy-metadata','SudachiPy','--copy-metadata','sudachidict_core',
       '--exclude-module','numpy','--exclude-module','tkinter',
       '--exclude-module','matplotlib','--exclude-module','IPython','--exclude-module','pytest')
    foreach ($asset in 'index.html','app.js','style.css','mark.svg','words.tsv','books.zip','sources.txt','playlist_lexicon.json',
                       'playlist-dictionary-ja.LICENSE','playlist-dictionary-en.LICENSE','playlist-dictionary-jpzh.LICENSE') {
        $options += @('--add-data', "$(Join-Path $PSScriptRoot $asset);.")
    }
    python -B -m PyInstaller @options (Join-Path $PSScriptRoot 'bridge.py')
    if ($LASTEXITCODE) { throw 'Build failed' }
} finally {
    Pop-Location
}
