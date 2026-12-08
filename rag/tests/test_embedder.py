from unittest.mock import Mock, patch

import numpy as np
import pytest
import requests

from rag.ingestion.embedder import Embedder


def test_embed_splits_batches_rejected_with_413():
    embedder = Embedder()

    def post(url, json, headers):
        response = Mock()
        if len(json["texts"]) > 1:
            rejected_response = requests.Response()
            rejected_response.status_code = 413
            response.raise_for_status.side_effect = requests.HTTPError(
                response=rejected_response
            )
        else:
            response.json.return_value = {
                "embeddings": [[float(len(json["texts"][0]))]]
            }
        return response

    with patch("rag.ingestion.embedder.requests.post", side_effect=post) as mocked_post:
        embeddings = embedder.embed(["first", "second"], batch_size=2)

    np.testing.assert_array_equal(embeddings, [[5.0], [6.0]])
    assert [len(call.kwargs["json"]["texts"]) for call in mocked_post.call_args_list] == [
        2, 1, 1
    ]


def test_embed_reraises_413_for_single_text():
    embedder = Embedder()
    response = Mock()
    rejected_response = requests.Response()
    rejected_response.status_code = 413
    response.raise_for_status.side_effect = requests.HTTPError(response=rejected_response)

    with (
        patch("rag.ingestion.embedder.requests.post", return_value=response),
        pytest.raises(requests.HTTPError),
    ):
        embedder.embed(["too large"], batch_size=1)
