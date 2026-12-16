//! Building actions on the queue's private snapshot. Only successful processing
//! spends stock; a blocked action still records both resource dependencies.

#[cfg(feature = "python")]
mod execute;

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    use pyo3::{types::PyModuleMethods, wrap_pyfunction};
    m.add_function(wrap_pyfunction!(execute::building_execute, m)?)
}

#[cfg(any(feature = "python", test))]
#[derive(Debug, PartialEq)]
struct Stock {
    water_ml: u64,
    portions: u64,
}

#[cfg(any(feature = "python", test))]
impl Stock {
    // Quantities are validated nonnegative i64s. Never subtract before checking
    // both balances, including the tie-break when both are insufficient.
    fn spend(&self, cost: &Self) -> Result<Self, &'static str> {
        if self.water_ml < cost.water_ml {
            Err("insufficient_water")
        } else if self.portions < cost.portions {
            Err("insufficient_ingredient")
        } else {
            Ok(Self {
                water_ml: self.water_ml - cost.water_ml,
                portions: self.portions - cost.portions,
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Stock;

    #[test]
    fn settle_both_or_neither() {
        let stock = |water_ml, portions| Stock { water_ml, portions };
        let cost = stock(200, 2);
        assert_eq!(stock(0, 0).spend(&cost), Err("insufficient_water"));
        assert_eq!(stock(200, 1).spend(&cost), Err("insufficient_ingredient"));
        assert_eq!(cost.spend(&cost), Ok(stock(0, 0)));
        let max = i64::MAX as u64;
        assert_eq!(stock(max, 3).spend(&cost), Ok(stock(max - 200, 1)));
    }
}
