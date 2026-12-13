//! Cross-check the literal measurements and the compiled public selector.
//! Run with: python3 clock.py --rust --check
use breakwater_core::{cadence::Cadence, controller::Controller};

fn main() {
    let c = Cadence::Responsive;
    for row in include_str!("clock.csv").lines().skip(1) {
        let values = row.split(',').skip(5).take(6);
        let samples: Vec<_> = c
            .probes()
            .into_iter()
            .zip(values)
            .map(|(target, ms)| (target, usize::from(target), ms.parse().unwrap()))
            .collect();
        let period = Controller::measured_for(c, &samples)
            .map(|ctrl| ctrl.interval_ms())
            .unwrap_or(0);
        println!("{period}");
    }
}
