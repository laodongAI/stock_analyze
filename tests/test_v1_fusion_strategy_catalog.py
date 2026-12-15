from application.services.v1_fusion_strategy_catalog import V1FusionStrategyCatalogService


class _Repository:
    def list_fusion_strategies(self, limit):
        return [{"strategy_id": "s1"}][:limit]

    def list_fusion_strategy_versions(self, limit):
        return [{"strategy_id": "s1", "version": 1}][:limit]

    def get_fusion_strategy(self, strategy_id, version):
        return {"strategy_id": strategy_id, "version": version}

    def save_fusion_strategy(self, strategy_id, name, description, config, execution):
        return {"strategy_id": strategy_id, "name": name, "config": config}


def test_v1_fusion_strategy_catalog_service_preserves_repository_contracts():
    service = V1FusionStrategyCatalogService(_Repository())
    assert service.list_strategies()[0]["strategy_id"] == "s1"
    assert service.list_versions()[0]["version"] == 1
    assert service.get("s1", 1)["version"] == 1
    assert service.save("s1", "name", "", {}, {})["name"] == "name"
