// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_i18n::I18n;

use crate::prelude::*;
use crate::scheduler::timespan::Timespan;
use crate::scheduler::timespan::TimespanUnit;

pub fn studied_today(cards: u32, secs: f32, tr: &I18n) -> String {
    // We no longer surface time-based stats (answer duration is intentionally
    // not stored/used), so only the card count is shown. `amount` is still
    // computed because the i18n signature carries it for other locales.
    let span = Timespan::from_secs(secs).natural_span();
    let unit = std::cmp::min(span.unit(), TimespanUnit::Minutes);
    let amount = span.to_unit(unit).as_unit();
    tr.statistics_studied_today(amount, cards).into()
}

impl Collection {
    pub fn studied_today(&mut self) -> Result<String> {
        let timing = self.timing_today()?;
        // Count DISTINCT cards (not review events) since the last MeerCAT reset,
        // so the "Studied N cards today" line matches the dashboard "Cards
        // studied today" tile and a card that comes back (learning steps,
        // relearn, remediation mixer) isn't double-counted. The reset epoch
        // zeroes it without deleting revlog history.
        let epoch = self.memory_fold_epoch();
        let today = self.storage.studied_today(timing.next_day_at, epoch)?;
        Ok(studied_today(today.cards, today.seconds as f32, &self.tr))
    }
}

#[cfg(test)]
mod test {
    use anki_i18n::I18n;

    use super::studied_today;

    #[test]
    fn today() {
        // temporary test of fluent term handling
        let tr = I18n::template_only();
        assert_eq!(
            &studied_today(3, 13.0, &tr).replace('\n', " "),
            "Studied 3 cards today"
        );
        assert_eq!(
            &studied_today(300, 5400.0, &tr).replace('\n', " "),
            "Studied 300 cards today"
        );
    }
}
