PYTHON ?= python3
LATEX ?= pdflatex
export PYTHONDONTWRITEBYTECODE = 1

.PHONY: verify test replay model paper ipsec-paper

verify: test
	$(PYTHON) -m analysis.replay --check
	$(PYTHON) -m analysis.research --check

test:
	$(PYTHON) -m unittest discover -s tests

replay:
	$(PYTHON) -m analysis.replay
	$(PYTHON) -m analysis.research

model:
	$(PYTHON) -m analysis.read_ahead

paper: verify
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode breakwater.tex
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode breakwater.tex

ipsec-paper: verify
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode ipsec.tex
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode ipsec.tex

# Linux only. These checks do not start a VPN or require privileges.
.PHONY: rust-check codec-check ci

rust-check:
	cd rust && cargo fmt --all -- --check
	cd rust && cargo clippy --workspace --locked --all-targets --all-features -- -D warnings
	cd rust && cargo test --workspace --locked
	cd rust && cargo test --workspace --locked --all-features
	cd rust && cargo build --workspace --release --locked
	cd rust && cargo run --quiet --locked --release -p breakwater-core --example capacity | diff -u core/examples/capacity.csv -
	cd rust && cargo run --quiet --locked --release -p breakwater-core --example capacity -- --responsive | diff -u core/examples/capacity-responsive.csv -

codec-check:
	@test -n "$(OPENVPN_ARCHIVE)" || { echo "Set OPENVPN_ARCHIVE to the OpenVPN 2.7.10 source tarball" >&2; exit 1; }
	mkdir -p rust/target
	rust/codec/build.sh "$(OPENVPN_ARCHIVE)" rust/target/breakwater-openvpn
	rust/target/breakwater-openvpn --version

ci: verify model rust-check codec-check
