from application.services.bond_profile_queries import BondProfileQueryService


class _Repository:
    def load_profile_industry_map(self):
        return {"123001": "electronics"}

    def get_bond_profile_as_of(self, code, as_of_date):
        return {"code": code, "as_of_date": as_of_date, "historical_evidence": "observed_version"}

    def get_bond_profile_history(self, code, limit):
        return [{"code": code, "observed_at": "2026-01-01"}][:limit]

    def get_bond_profile_events_as_of(self, code, as_of_date):
        return [{"code": code, "observed_at": as_of_date}]


def test_bond_profile_query_service_preserves_point_in_time_contracts():
    service = BondProfileQueryService(_Repository())
    assert service.industry_map()["123001"] == "electronics"
    assert service.as_of("123001", "2026-01-01")["historical_evidence"] == "observed_version"
    assert service.history("123001")[0]["code"] == "123001"
    assert service.events_as_of("123001", "2026-01-01")[0]["observed_at"] == "2026-01-01"
