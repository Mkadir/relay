import pytest

from migrate_sqlite_to_postgres import check_duplicates, inspect_source


def test_missing_required_table_is_fatal(store):
    store.write("DROP TABLE messages")
    with pytest.raises(RuntimeError, match="messages"):
        inspect_source(store.db)


def test_broken_schema_is_fatal(store):
    store.write("ALTER TABLE users RENAME COLUMN bot_id TO wrong")
    with pytest.raises(RuntimeError, match="bot_id"):
        inspect_source(store.db)


def test_missing_optional_table_is_reported(store):
    store.write("DROP TABLE settings")
    with pytest.warns(UserWarning, match="settings"):
        columns = inspect_source(store.db)
    assert "settings" not in columns


@pytest.mark.parametrize("table", ["messages", "updates"])
def test_report_duplicate_count_in_legacy_database(store, table):
    if table == "messages":
        store.write("DROP INDEX messages_identity")
        store.write("ALTER TABLE messages DROP COLUMN chat_id")
        store.write("""INSERT INTO messages(bot_id, user_id, message_id, text)
                       VALUES ('b','7','1',NULL), ('b','7','1','full'), ('b','7','1','full')""")
    else:
        store.write("DROP INDEX updates_identity")
        store.write("ALTER TABLE updates DROP COLUMN payload_hash")
        store.write("""INSERT INTO updates(bot_id, kind, payload)
                       VALUES ('b','test',x'00'), ('b','test',x'00'), ('b','test',x'00')""")
    with pytest.raises(RuntimeError, match=f"{table}: 2 ta"):
        check_duplicates(store.db, inspect_source(store.db))
    assert store.one(f"SELECT COUNT(*) FROM {table}")[0] == 3
