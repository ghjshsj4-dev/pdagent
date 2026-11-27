import tempfile
import unittest
from pathlib import Path

from pdagent.rag import KnowledgeIndex
from pdagent.state import read_events


class TestRAG(unittest.TestCase):
    def test_bm25_retrieval_and_logging(self) -> None:
        index = KnowledgeIndex()
        self.assertGreaterEqual(len(index.docs), 20)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            hits = index.retrieve(
                "negative setup slack ABC_AREA clock period",
                top_k=3,
                run_id="run_01",
                state_dir=state_dir,
            )
            print("\nTop RAG hits:", [h["doc_id"] for h in hits])
            self.assertEqual(len(hits), 3)
            events = read_events(state_dir)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_type"], "rag_retrieval")
            self.assertEqual(events[0]["doc_ids"], [h["doc_id"] for h in hits])


if __name__ == "__main__":
    unittest.main()
