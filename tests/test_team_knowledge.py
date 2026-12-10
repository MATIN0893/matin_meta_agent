from core import team

def test_team_knowledge_round_trip(monkeypatch):
    records = []
    monkeypatch.setattr(team.knowledge, "search_knowledge", lambda query, limit: [{"category": "team_exchange", "source_title": "Forge", "summary": "Check forms"}])
    monkeypatch.setattr(team.knowledge, "add_knowledge", lambda entry: records.append(entry) or len(records))
    pushed = []
    monkeypatch.setattr(team.kb_sync, "push", lambda: pushed.append(True) or True)
    assert team.load_team_knowledge() == [{"role": "Forge", "text": "Check forms"}]
    team.save_team_knowledge([{ "role": "Forge", "text": "Validate all form inputs" }])
    assert len(records) == 1
    assert records[0]["category"] == "team_exchange"
    assert pushed == [True]

def test_team_knowledge_empty_does_not_push(monkeypatch):
    pushed = []
    monkeypatch.setattr(team.kb_sync, "push", lambda: pushed.append(True) or True)
    team.save_team_knowledge([])
    assert pushed == []
