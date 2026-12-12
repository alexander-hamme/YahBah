"""Status poller backfill: it searches every user's profile address (from applicant_profile), not one YAML file.

Real test database; Gmail is a fake that records the search queries."""
from yahbah.gmail import poller


class _SearchingGmail:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def _search_messages(self, query, max_results=100):
        self.queries.append(query)
        return [{"id": "shared"}, {"id": f"m{len(self.queries)}"}]


async def test_backfill_searches_every_users_profile_address(db) -> None:
    await db.seed_profile(email="Ada@Harness.Example")
    bob = await db.seed_user("bob", "Bob")
    await db.seed_profile(user_id=bob, email="bob@harness.example")
    await db.seed_run()
    gmail = _SearchingGmail()

    messages = await poller._search_since_oldest_run(gmail)

    targets = sorted(q.split(" after:")[0] for q in gmail.queries)
    assert targets == ["to:ada+*@harness.example", "to:ada@harness.example",
                       "to:bob+*@harness.example", "to:bob@harness.example"]
    ids = [m["id"] for m in messages]
    assert ids.count("shared") == 1 and len(ids) == 5  # deduplicated across queries


async def test_backfill_without_profiles_or_runs_searches_nothing(db) -> None:
    gmail = _SearchingGmail()
    await db.seed_run()
    assert await poller._search_since_oldest_run(gmail) == []  # no profile row

    await db.execute("DELETE FROM application_run")
    await db.seed_profile()
    assert await poller._search_since_oldest_run(gmail) == []  # no run
    assert gmail.queries == []
