from sqlalchemy import event
from sqlalchemy.orm import Session


def test_settings_gets_do_not_create_or_commit_settings(client, api_session_factory):
    commits = []

    def record_commit(session):
        commits.append(session)

    event.listen(Session, "before_commit", record_commit)
    try:
        for path in (
            "/api/settings/commission",
            "/api/settings/market-category",
            "/api/settings/market-filters",
            "/api/settings/background",
            "/api/auto-copy",
            "/api/original-watch",
        ):
            response = client.get(path)
            assert response.status_code == 200, f"{path}: {response.text}"
    finally:
        event.remove(Session, "before_commit", record_commit)

    assert commits == []
    with api_session_factory() as db:
        from app.db.models import AppSettings

        assert db.get(AppSettings, 1) is None
