from sqlalchemy.engine import make_url


TEST_DATABASE_NAME = "multi_tenant_rag_test"
TEST_DATABASE_HOST = "192.168.2.231"
TEST_DATABASE_PORT = 5432


def require_test_database(
    database_url: str,
    operation: str = "operation",
    expected_username: str | None = None,
) -> None:
    """Allow test operations only on the approved test database."""
    url = make_url(database_url)

    if url.database != TEST_DATABASE_NAME:
        raise RuntimeError(
            f"Refusing {operation}: unexpected database '{url.database}'."
        )

    if url.host != TEST_DATABASE_HOST or url.port != TEST_DATABASE_PORT:
        raise RuntimeError(
            f"Refusing {operation}: unexpected database host or port."
        )

    if expected_username and url.username != expected_username:
        raise RuntimeError(
            f"Refusing {operation}: expected role '{expected_username}', "
            f"got '{url.username}'."
        )