import json
import subprocess
import sys
import unittest


class TestMCPProtocol(unittest.TestCase):
    def test_stdio_initialize_list_and_call_conformance(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_report_images", "arguments": {"run_id": "nonexistent_run_xyz"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "run_flow", "arguments": {"clock_period_ns": 0.5}}},
        ]
        stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "pdagent.mcp_server"],
            input=stdin_data,
            text=True,
            capture_output=True,
            shell=False,
            timeout=15,
            check=True,
        )
        responses = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(responses), 4)  # notification produces no response

        # 1) initialize
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "pdagent-mcp")

        # 2) tools/list
        tools = responses[1]["result"]["tools"]
        self.assertEqual(len(tools), 4)
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))

        # 3) valid read-only call
        self.assertFalse(responses[2]["result"]["isError"])
        body = json.loads(responses[2]["result"]["content"][0]["text"])
        self.assertEqual(body["images"], [])

        # 4) write tool (run_flow) is NOT exposed on read-only MCP server
        self.assertIn("error", responses[3])
        self.assertEqual(responses[3]["error"]["code"], -32601)



    def test_invalid_params_and_path_traversal_rejected(self) -> None:
        from pdagent.mcp_server import handle_request
        r1 = handle_request({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "get_run_digest", "arguments": {}}})
        self.assertEqual(r1["error"]["code"], -32602)
        r2 = handle_request({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "get_run_digest", "arguments": {"run_id": "../../etc/passwd"}}})
        self.assertEqual(r2["error"]["code"], -32602)
        r3 = handle_request({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(r3["error"]["code"], -32601)

if __name__ == "__main__":
    unittest.main()
