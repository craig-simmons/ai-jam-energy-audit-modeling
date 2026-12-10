"""Step 2 review 3, finding 4: a reader refuses an inventory table intake recorded that is gone."""
import pytest

from eam_intake import IntakeError
from eam_intake import inventory as inv


@pytest.mark.parametrize("gone", [inv.LONG, inv.WIDE])
def test_a_recorded_inventory_table_that_is_missing_is_refused(ran, gone):
    assert inv.verify_tables(ran)["outputs"][gone]
    (ran / gone).unlink()
    with pytest.raises(IntakeError, match="missing") as e:
        inv.verify_tables(ran)
    assert gone in str(e.value) and "rerun intake's inventory" in str(e.value).lower()


def test_both_tables_gone_with_the_record_still_there_is_refused(ran):
    (ran / inv.LONG).unlink()
    (ran / inv.WIDE).unlink()
    with pytest.raises(IntakeError, match="missing"):
        inv.verify_tables(ran)


def test_a_reader_of_one_table_is_not_stopped_by_the_other(ran):
    (ran / inv.LONG).unlink()
    assert inv.verify_tables(ran, names=(inv.WIDE,)) is not None
