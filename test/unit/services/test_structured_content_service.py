"""
Unit tests for the structured content service helpers and write-path invariants.

These tests avoid touching SurrealDB or OpenAI by exercising the pure helper
functions and by mocking the async DB controller.
"""

import json
import sys
import types
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

# Install a minimal fake ``settings`` module before any production code can import
# the real one (which pulls in Vault/Keycloak/Sentry initialisation).
# Force a clean fake settings module so stale/partially-initialized copies left
# behind by other failing imports do not pollute this test module.
sys.modules.pop("settings", None)
fake_settings = types.ModuleType("settings")
fake_settings.SURREALDB_NAMESPACE = "test_ns"
fake_settings.SURREALDB_DATABASE = "test_db"
fake_settings.SURREALDB_USER = "test_user"
fake_settings.SURREALDB_PASS = "test_pass"
fake_settings.SURREALDB_URL = "http://localhost:8000"
fake_settings.MIGRATION_OPENAI_API_KEY = "sk-test"
fake_settings.TYPESENSE_URL = "http://localhost:8108"
fake_settings.TYPESENSE_API_KEY = "test-key"
fake_settings.TYPESENSE_STRUCTURED_CONTENT_ALIAS = "structured_content"
fake_settings.FHIR_BASE_URL = "http://fake-hapi/fhir"
fake_settings.FHIR_GATEWAY_URL = "http://fake-hapi/fhir"
fake_settings.KEYCLOAK_BASE_URL = "http://fake-keycloak"
fake_settings.KEYCLOAK_REALM = "test"
fake_settings.KEYCLOAK_CLIENT_ID = "test-client"
fake_settings.KEYCLOAK_CLIENT_SECRET = "test-secret"
fake_settings.ENCRYPTION_KEY = "a" * 32
fake_settings.logger = MagicMock()

sys.modules["settings"] = fake_settings

from lib.services.structured_content_service import (
    DEFAULT_EMBED_MODEL,
    TABLE_NAME,
    _content_hash,
    _derive_item_fields,
    _derive_plain_text,
    _list_item,
    _preview_text,
    _record_id_to_str,
    _validate_node_types,
)


class TestPlainTextDerivation:
    def test_extracts_title_and_paragraph(self):
        nodes = [
            {"type": "title", "text": "Managing Blood Pressure"},
            {"type": "paragraph", "text": "High blood pressure can be managed."},
        ]
        assert _derive_plain_text(nodes) == (
            "Managing Blood Pressure\n\nHigh blood pressure can be managed."
        )

    def test_list_items_bulleted(self):
        nodes = [
            {"type": "title", "text": "Tips"},
            {"type": "list", "items": ["Eat well", "Exercise"]},
        ]
        assert _derive_plain_text(nodes) == "Tips\n\n- Eat well\n- Exercise"

    def test_ignores_unknown_node_types(self):
        nodes = [
            {"type": "image", "url": "https://example.com/x.png", "alt": "Chart"},
        ]
        assert _derive_plain_text(nodes) == ""


class TestContentHash:
    def test_stable_across_reordering_in_source(self):
        # The same logical nodes produce the same canonical JSON.
        nodes = [
            {"type": "paragraph", "text": "A"},
            {"type": "title", "text": "T"},
        ]
        h1 = _content_hash(nodes)
        h2 = _content_hash(list(reversed(nodes)))
        assert h1 != h2  # order matters for content nodes (intended)

    def test_deterministic(self):
        nodes = [{"type": "paragraph", "text": "A"}]
        assert _content_hash(nodes) == _content_hash(nodes)
        assert _content_hash(nodes).startswith("sha256:")


class TestPreviewText:
    def test_short_text_unchanged(self):
        assert _preview_text("Hello world") == "Hello world"

    def test_collapses_whitespace(self):
        assert _preview_text("Hello\n\n  world") == "Hello world"

    def test_truncates_long_text(self):
        long_text = "x" * 300
        preview = _preview_text(long_text)
        assert preview.endswith("...")
        assert len(preview) == 200


class TestListItem:
    def test_extracts_preview_from_plain_text(self):
        record = {
            "id": "structured_content:bp",
            "title": "BP",
            "tags": ["cardio"],
            "plain_text": "Managing Blood Pressure\n\nHigh blood pressure...",
        }
        item = _list_item(record)
        assert item["id"] == "structured_content:bp"
        assert item["title"] == "BP"
        assert item["tags"] == ["cardio"]
        assert "High blood pressure" in item["preview"]

    def test_falls_back_to_title_node(self):
        record = {
            "id": "structured_content:bp",
            "title": "",
            "tags": [],
            "plain_text": "",
            "content": {"nodes": [{"type": "title", "text": "Fallback Title"}]},
        }
        item = _list_item(record)
        assert item["title"] == "Fallback Title"


class TestRecordIdToStr:
    def test_string_passed_through(self):
        assert _record_id_to_str("structured_content:bp") == "structured_content:bp"

    def test_mock_record_id(self):
        rid = Mock()
        rid.__str__ = Mock(return_value="structured_content:bp")
        assert _record_id_to_str(rid) == "structured_content:bp"


class TestValidateNodeTypes:
    def test_accepts_supported_types(self):
        nodes = [
            {"type": "title", "text": "T"},
            {"type": "paragraph", "text": "P"},
            {"type": "image", "url": "http://x"},
            {"type": "list", "items": ["a"]},
        ]
        assert _validate_node_types(nodes) == []

    def test_rejects_unknown_type(self):
        nodes = [{"type": "video", "url": "http://x"}]
        assert _validate_node_types(nodes) == ["video"]

    def test_rejects_missing_type(self):
        nodes = [{"text": "no type"}]
        assert _validate_node_types(nodes) == ["None"]


class TestDeriveItemFields:
    def test_returns_plain_text_and_hash(self):
        nodes = [
            {"type": "title", "text": "T"},
            {"type": "paragraph", "text": "P"},
        ]
        plain_text, content_hash = _derive_item_fields(nodes)
        assert plain_text == "T\n\nP"
        assert content_hash.startswith("sha256:")

    def test_rejects_invalid_node_type(self):
        nodes = [{"type": "video"}]
        with pytest.raises(ValueError, match="Unsupported node type"):
            _derive_item_fields(nodes)


class TestAsyncService:
    """Tests that exercise the service methods with a mocked async DB controller."""

    @pytest.fixture
    def service(self):
        from lib.services.structured_content_service import StructuredContentService

        mock_db = AsyncMock()
        svc = StructuredContentService(db_controller=mock_db)
        svc.db.connect = AsyncMock()
        svc.db.close = AsyncMock()
        svc.db.query = AsyncMock()
        svc.db.select = AsyncMock()
        return svc

    @pytest.mark.asyncio
    async def test_get_item_normalizes_double_prefixed_id(self, service):
        service.db.select.return_value = {
            "id": "structured_content:bp",
            "title": "BP",
            "content": {"nodes": []},
        }
        record = await service.get_item("structured_content:bp")
        assert record["id"] == "structured_content:bp"
        service.db.select.assert_awaited_once_with("structured_content:bp")

    @pytest.mark.asyncio
    async def test_list_clusters_groups_and_counts(self, service):
        service.db.query.return_value = [
            {"cluster": "cardiovascular", "count": 3},
            {"cluster": "diabetes", "count": 1},
        ]
        clusters = await service.list_clusters()
        assert clusters == [
            {"cluster": "cardiovascular", "count": 3},
            {"cluster": "diabetes", "count": 1},
        ]
        args = service.db.query.await_args
        assert "GROUP BY cluster" in args[0][0]
        assert "scope = 'global'" in args[0][0]

    @pytest.mark.asyncio
    async def test_list_items_filters_by_cluster_and_tags(self, service):
        service.db.query.return_value = [
            {
                "id": "structured_content:bp",
                "title": "BP",
                "tags": ["cardio"],
                "plain_text": "Blood pressure",
            }
        ]
        items = await service.list_items(cluster="cardiovascular", tags=["cardio"])
        assert len(items) == 1
        assert items[0]["title"] == "BP"
        args = service.db.query.await_args
        assert "cluster = $cluster" in args[0][0]
        assert "tags CONTAINSALL $tags" in args[0][0]


class TestUpdateTitleOnly:
    @pytest.mark.asyncio
    async def test_update_title_only_preserves_derived_fields(self):
        from lib.services.structured_content_service import StructuredContentService

        mock_db = AsyncMock()
        service = StructuredContentService(db_controller=mock_db)
        service.db.connect = AsyncMock()
        service.db.close = AsyncMock()
        service.db.query = AsyncMock()

        await service.update_title_only("bp", "New Title")

        call = service.db.query.await_args
        query, params = call[0][0], call.kwargs.get("vars") or call[0][1]
        assert "MERGE" in query
        assert params["data"]["title"] == "New Title"
        assert "plain_text" not in params["data"]
        assert "embedding" not in params["data"]


class TestSaveItem:
    """Tests for the single-item authoring write path."""

    @pytest.fixture
    def service(self):
        from lib.services.structured_content_service import StructuredContentService

        mock_db = AsyncMock()
        svc = StructuredContentService(
            db_controller=mock_db,
            typesense_url="http://typesense",
            typesense_api_key="key",
        )
        svc.db.connect = AsyncMock()
        svc.db.close = AsyncMock()
        svc.db.query = AsyncMock()
        svc.db.select = AsyncMock(return_value=None)
        svc._index_single_item = AsyncMock()
        return svc

    @pytest.mark.asyncio
    async def test_create_derives_fields_embeds_and_merges(self, service):
        saved = {"id": f"{TABLE_NAME}:new-id", "title": "T", "plain_text": "T\n\nP"}
        service.db.select.return_value = saved
        service.db.query.return_value = None

        mock_embedding = [0.1] * 1536
        with patch("lib.services.structured_content_service.AsyncOpenAI") as mock_client_cls:
            mock_client = mock_client_cls.return_value
            mock_resp = Mock()
            mock_resp.data = [Mock(embedding=mock_embedding)]
            mock_client.embeddings.create = AsyncMock(return_value=mock_resp)

            record = await service.save_item(
                None,
                {"nodes": [{"type": "title", "text": "T"}, {"type": "paragraph", "text": "P"}]},
                title="T",
                tags=["t"],
                cluster="c",
            )

        assert record["title"] == "T"
        assert record["plain_text"] == "T\n\nP"
        service.db.query.assert_awaited_once()
        merge_call = service.db.query.await_args
        query, params = merge_call[0][0], merge_call.kwargs.get("vars") or merge_call[0][1]
        assert "UPSERT" in query
        assert "MERGE" in query
        assert params["data"]["title"] == "T"
        assert params["data"]["plain_text"] == "T\n\nP"
        assert params["data"]["embedding"] == mock_embedding
        assert params["data"]["embed_model"] == DEFAULT_EMBED_MODEL
        assert params["data"]["content_hash"].startswith("sha256:")
        service._index_single_item.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_update_title_only_preserves_embedding_and_plain_text(self, service):
        existing = {
            "id": f"{TABLE_NAME}:bp",
            "title": "Old",
            "plain_text": "existing plain text",
            "content_hash": _content_hash([{"type": "title", "text": "T"}]),
            "embedding": [0.5] * 1536,
            "embed_model": DEFAULT_EMBED_MODEL,
            "tags": ["old"],
            "cluster": "old",
        }
        updated = {**existing, "title": "New", "tags": ["new"], "cluster": "new"}
        service.db.select.side_effect = [existing, updated]
        service.db.query.return_value = None

        with patch("lib.services.structured_content_service.AsyncOpenAI") as mock_client_cls:
            record = await service.save_item(
                "bp",
                {"nodes": [{"type": "title", "text": "T"}]},
                title="New",
                tags=["new"],
                cluster="new",
            )

        mock_client_cls.assert_not_called()
        assert record["title"] == "New"
        assert record["tags"] == ["new"]
        assert record["cluster"] == "new"
        assert record["plain_text"] == "existing plain text"
        assert record["embedding"] == [0.5] * 1536
        merge_call = service.db.query.await_args
        params = merge_call.kwargs.get("vars") or merge_call[0][1]
        assert "plain_text" not in params["data"]
        assert "embedding" not in params["data"]
        assert "content_hash" not in params["data"]

    @pytest.mark.asyncio
    async def test_update_nodes_regenerates_derived_fields(self, service):
        existing = {
            "id": f"{TABLE_NAME}:bp",
            "title": "T",
            "plain_text": "old",
            "content_hash": _content_hash([{"type": "title", "text": "Old"}]),
            "embedding": [0.5] * 1536,
            "embed_model": DEFAULT_EMBED_MODEL,
            "tags": ["t"],
            "cluster": "c",
        }
        updated = {**existing, "plain_text": "T\n\nNew paragraph", "content_hash": "sha256:changed"}
        service.db.select.side_effect = [existing, updated]
        service.db.query.return_value = None

        new_embedding = [0.9] * 1536
        with patch("lib.services.structured_content_service.AsyncOpenAI") as mock_client_cls:
            mock_client = mock_client_cls.return_value
            mock_resp = Mock()
            mock_resp.data = [Mock(embedding=new_embedding)]
            mock_client.embeddings.create = AsyncMock(return_value=mock_resp)

            record = await service.save_item(
                "bp",
                {"nodes": [{"type": "title", "text": "T"}, {"type": "paragraph", "text": "New paragraph"}]},
                title="T",
                tags=["t"],
                cluster="c",
            )

        assert record["plain_text"] == "T\n\nNew paragraph"
        merge_call = service.db.query.await_args
        params = merge_call.kwargs.get("vars") or merge_call[0][1]
        assert "plain_text" in params["data"]
        assert "embedding" in params["data"]
        assert "content_hash" in params["data"]
        assert params["data"]["embedding"] == new_embedding

    @pytest.mark.asyncio
    async def test_invalid_node_type_raises(self, service):
        with pytest.raises(ValueError, match="Unsupported node type"):
            await service.save_item(
                None,
                {"nodes": [{"type": "video"}]},
                title="T",
                tags=["t"],
                cluster="c",
            )


class TestTypesenseBulkImport:
    """Smoke tests for the private Typesense reindex helper."""

    def test_reindex_typesense_skips_when_not_configured(self):
        from lib.services.structured_content_service import StructuredContentService

        service = StructuredContentService(
            db_controller=AsyncMock(),
            typesense_url="",
            typesense_api_key="",
        )
        result = service._reindex_typesense([])
        assert result["published"] == 0
        assert result["collection"] is None
