.PHONY: serve bridge open check build
serve bridge:
	python -B bridge.py

open:
	python -B bridge.py --open

check:
	python -B -m unittest discover -v
	node --check app.js

build:
	powershell -NoProfile -File build.ps1
