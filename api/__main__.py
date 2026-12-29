"""``python -m api``: serve on 127.0.0.1 only."""
import uvicorn

from services_guide.moh_index import default_index

if __name__ == "__main__":
    index = default_index()
    if index is not None:
        index.warm()  # load the search model in the background, before the first query
    uvicorn.run("api.main:create_app", factory=True, host="127.0.0.1", port=8000)
