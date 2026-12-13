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

# Full classifiers are separate from the quick integrity checks in verify.
STUDY := research/responsive
.PHONY: responsive-replay responsive-model responsive-temporal responsive-proof responsive-paper
responsive-replay:
	@set -e; for s in clock pulse reorder tuning inflight interactive transitions durability sites blocks verification budget \
			drift foreground footprint fraction rotation periods period_trial frontier longview duplex losses \
			sensitivity demand flight encoder audit; do \
		echo "Checking $$s"; $(PYTHON) $(STUDY)/$$s.py --check >/dev/null; \
	done
	$(PYTHON) $(STUDY)/pulse.py --long --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --repeat --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --wait --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --blind --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --series pilot --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --series confirm --check >/dev/null
	$(PYTHON) $(STUDY)/foreground.py --series tail --check >/dev/null
	$(PYTHON) $(STUDY)/rotation.py --short --check >/dev/null
	$(PYTHON) $(STUDY)/period_trial.py --confirm --check >/dev/null
	$(PYTHON) $(STUDY)/sites.py --verify --check >/dev/null
	$(PYTHON) $(STUDY)/sites.py --direction --check >/dev/null
	$(PYTHON) $(STUDY)/composition.py --check >/dev/null
	$(PYTHON) $(STUDY)/sites.py --release-tls --check >/dev/null
	$(PYTHON) $(STUDY)/sites.py --release-direction --check >/dev/null
	$(PYTHON) $(STUDY)/composition.py --release --check >/dev/null
	$(PYTHON) $(STUDY)/verification.py --release --check >/dev/null
	@set -e; for s in pages pressure; do \
		echo "Checking all five series for $$s"; \
		$(PYTHON) $(STUDY)/$$s.py --check >/dev/null; \
		$(PYTHON) $(STUDY)/$$s.py --final --check >/dev/null; \
		$(PYTHON) $(STUDY)/$$s.py --verify --check >/dev/null; \
		$(PYTHON) $(STUDY)/$$s.py --threshold --check >/dev/null; \
		$(PYTHON) $(STUDY)/$$s.py --release --check >/dev/null; \
	done
	$(PYTHON) $(STUDY)/stock.py --check >/dev/null
	@set -e; for s in outer busy ike http-first http-repeat http outer-final busy-final ike-final \
			verify-echo verify-busy verify-ike verify-http utilization \
			release-echo release-busy release-ike release-http release-load; do \
		echo "Checking $$s"; $(PYTHON) $(STUDY)/stock.py --$$s --check >/dev/null; \
	done
	$(PYTHON) $(STUDY)/access.py --check >/dev/null
	$(PYTHON) $(STUDY)/access.py --observer blocks --check >/dev/null
	$(PYTHON) $(STUDY)/comparison.py --check
	$(PYTHON) $(STUDY)/report.py --check

# These are optional CPU-only PyTorch replays on the recorded build.
responsive-temporal:
	$(PYTHON) $(STUDY)/temporal.py --check >/dev/null
	$(PYTHON) $(STUDY)/verification.py --temporal --check >/dev/null
	$(PYTHON) $(STUDY)/composition.py --temporal --check >/dev/null
	$(PYTHON) $(STUDY)/verification.py --release --temporal --check >/dev/null
	$(PYTHON) $(STUDY)/composition.py --release --temporal --check >/dev/null
	$(PYTHON) $(STUDY)/access.py --observer temporal --check >/dev/null

# Optional. Uses Z3's Python bindings, separate from the data replays.
responsive-proof:
	$(PYTHON) $(STUDY)/ledger.py --check

responsive-model:
	$(PYTHON) $(STUDY)/clock.py --rust --check >/dev/null
	$(PYTHON) $(STUDY)/pulse.py --rust --check >/dev/null
	$(PYTHON) $(STUDY)/replay.py --check >/dev/null
	$(PYTHON) $(STUDY)/twins.py --check >/dev/null
	$(PYTHON) $(STUDY)/demand.py --rust map24 --check >/dev/null
	$(PYTHON) $(STUDY)/controls.py --check >/dev/null

responsive-paper:
	$(PYTHON) $(STUDY)/report.py --check
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode responsive.tex
	cd paper && $(LATEX) -halt-on-error -interaction=nonstopmode responsive.tex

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
