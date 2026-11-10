import types

import pandas as pd
from dealwise.ui.common import clicked_ref, table_rows


def evt(row, col=0):
    return types.SimpleNamespace(index=[row, col])


def test_clicked_ref_from_dataframe_list_and_dict():
    rows = [["aaa11111", "A"], ["bbb22222", "B"]]
    df = pd.DataFrame(rows, columns=["Ref", "Title"])
    assert clicked_ref(df, evt(1, 1)) == "bbb22222"  # any column in the row selects the row
    assert clicked_ref(rows, evt(0)) == "aaa11111"
    assert clicked_ref({"headers": ["Ref", "Title"], "data": rows}, evt(1)) == "bbb22222"


def test_clicked_ref_follows_the_displayed_order_after_sorting():
    df = pd.DataFrame([["bbb22222", "B"], ["aaa11111", "A"]], columns=["Ref", "Title"])  # user sorted by Title
    assert clicked_ref(df, evt(0)) == "bbb22222"


def test_clicked_ref_is_safe_on_bad_input():
    assert clicked_ref([], evt(0)) is None
    assert clicked_ref([["", ""]], evt(0)) is None  # the blank placeholder row
    assert clicked_ref(None, evt(0)) is None
    assert clicked_ref([["x"]], types.SimpleNamespace()) is None


def test_empty_tables_are_sent_as_one_blank_row():
    assert table_rows([], 3) == [["", "", ""]] and table_rows([["a"]], 3) == [["a"]]
