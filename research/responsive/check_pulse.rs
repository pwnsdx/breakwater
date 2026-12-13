//! Cross-check both rate selectors, including rejection and incomplete samples.
use breakwater_core::{
    cadence::{Cadence, MIN_TRAIN, RESPONSIVE_PREFILL, TRAIN_SLOTS},
    controller::Controller,
};

fn period(row: &str) -> (u64, u64, u64) {
    let c = Cadence::Responsive;
    let fields = row.split(',').collect::<Vec<_>>();
    let samples = std::array::from_fn::<_, 6, _>(|i| {
        let n = c.probes()[i];
        (n, usize::from(n) - 4, fields[5 + i].parse().unwrap())
    });
    let Ok(mut ctrl) = Controller::measured_for(c, &samples) else {
        return (0, 0, 0);
    };
    let original = ctrl.interval_ms();
    let n = fields[22..32].iter().take_while(|v| !v.is_empty()).count();
    if n < MIN_TRAIN {
        return (original, original, original);
    }
    let marks = |index: usize| {
        fields[index..index + n]
            .iter()
            .map(|v| v.parse::<u64>().unwrap())
            .collect::<Vec<_>>()
    };
    let writes = marks(12);
    let replies = marks(22);
    ctrl.enable_queue_tolerance();
    assert!(ctrl.begin_train());
    for _ in 1..RESPONSIVE_PREFILL {
        ctrl.paced_slot(ctrl.next_ms(), 0).unwrap().unwrap();
    }
    // Replay the decision, without assuming punctual wakeups in the captures.
    ctrl.check(ctrl.next_ms().max(replies[n - 1])).unwrap();
    assert!(ctrl.confirm_train(&writes, &replies));
    let selected = ctrl.interval_ms();
    (
        original,
        if n == TRAIN_SLOTS { selected } else { original },
        selected,
    )
}

fn main() {
    for data in [include_str!("pulse.csv"), include_str!("long-clock.csv")] {
        for row in data.lines().skip(1) {
            let (before, whole, selected) = period(row);
            println!("{before} {whole} {selected}");
        }
    }
}
