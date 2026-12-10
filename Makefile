# macOS / Linux convenience targets. Windows users: see README.
PY := .venv/bin/python

.PHONY: setup sync reindex test run web clean
setup:
	./setup.sh --no-sync
sync: setup
	$(PY) -m roku_docs.sync
reindex:
	$(PY) -m roku_docs.sync --index-only
test:
	$(PY) -m unittest discover -s tests -v
run:
	./run-server.sh
web:
	./run-web.sh
clean:
	rm -rf .venv
