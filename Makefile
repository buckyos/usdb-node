.PHONY: build web-build test

build: web-build
	cargo build --locked

web-build:
	npm --prefix web ci --ignore-scripts --no-audit --no-fund
	npm --prefix web run build

test: build
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked
	python3 -B -m unittest discover -s tests -v
