import json

from githubkit import GitHub
from githubkit._httpx import httpx


def test_graphql_paginate_extracts_page_info_across_sibling_dicts():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        cursor = body.get("variables", {}).get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "viewer": {"login": "octocat"},
                        "repository": {
                            "issues": {
                                "nodes": [{"number": 1}],
                                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                            }
                        },
                    }
                },
            )
        assert cursor == "c1"
        return httpx.Response(
            200,
            json={
                "data": {
                    "viewer": {"login": "octocat"},
                    "repository": {
                        "issues": {
                            "nodes": [{"number": 2}],
                            "pageInfo": {"hasNextPage": False, "endCursor": "c2"},
                        }
                    },
                }
            },
        )

    g = GitHub(transport=httpx.MockTransport(handler), http_cache=False)
    pages = list(g.graphql.paginate("query($cursor: String) { ... }"))
    assert [p["repository"]["issues"]["nodes"][0]["number"] for p in pages] == [1, 2]
