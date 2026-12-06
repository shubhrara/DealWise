from dealwise.devtools import seed_demo
from dealwise.services import ContractFilters
from dealwise.services.metrics import compute_dashboard


def test_seed_then_remove_leaves_real_data_alone(engine, root, svc_for, admin, add):
    real = add(svc_for(admin), "Real contract", "Real Vendor Co")
    n = seed_demo.seed(engine, root)
    assert n == 9
    m = compute_dashboard(engine, admin, storage_root=root)
    assert m.agreements >= 6 and m.scheduled == 1 and m.deadlines  # shows every dashboard feature
    seed_demo.remove(engine, root)
    left = svc_for(admin).list(view="all")
    assert [v.id for v in left] == [real.id]
    assert svc_for(admin).list(ContractFilters(search="demo")) == []


def test_seed_is_visible_to_admin_only_where_private(engine, root, svc_for, admin, bob):
    seed_demo.seed(engine, root)
    assert any("restricted" in v.c.title for v in svc_for(admin).list())
    assert not any("restricted" in v.c.title for v in svc_for(bob).list())
