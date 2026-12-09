import pytest
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from rag.ingestion.embedder import Embedder
from rag.ingestion.faiss_indexer import FAISSIndexer
from rag.retrieval.faiss_retriever import FAISSRetriever
from rag.retrieval.acl_filter import QueryIdentity
from pathlib import Path

FAISS_INDEX_DIR = Path(__file__).parent.parent / "ingestion" / "output" / "faiss_index"

@pytest.fixture(scope="session")
def embedder():
    return Embedder()

@pytest.fixture(scope="session")
def faiss_indexer(embedder):
    return FAISSIndexer(FAISS_INDEX_DIR, embedder.dimension)

@pytest.fixture(scope="session")
def retriever(embedder, faiss_indexer):
    return FAISSRetriever(FAISS_INDEX_DIR, embedder)

# Test identities
@pytest.fixture
def admin_identity():
    return QueryIdentity(
        user_id="admin-001",
        tenant_id="acme",
        role="admin",
        clearance=3,
        groups=["engineering", "marketing"]
    )

@pytest.fixture
def member_identity():
    return QueryIdentity(
        user_id="member-001",
        tenant_id="acme",
        role="member",
        clearance=1,
        groups=["finance"]
    )

@pytest.fixture
def confidential_identity():
    return QueryIdentity(
        user_id="conf-001",
        tenant_id="acme",
        role="member",
        clearance=2,
        groups=["marketing"]
    )

@pytest.fixture
def cross_tenant_identity():
    return QueryIdentity(
        user_id="globex-user",
        tenant_id="globex",
        role="member",
        clearance=1,
        groups=["finance"]
    )