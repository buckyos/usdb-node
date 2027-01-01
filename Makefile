.PHONY: build web-build app-build test

build: web-build
	cargo build --locked

web-build:
	npm --prefix web ci --ignore-scripts --no-audit --no-fund
	npm --prefix web run build

app-build:
	npm --prefix web run build -- --mode buckyos

test: build
	$(MAKE) app-build
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked
	node tests/ood-delivery.test.mjs
	node tests/ood-desktop.test.mjs
	python3 -B -m unittest discover -s tests -v
