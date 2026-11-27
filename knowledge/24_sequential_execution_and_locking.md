# Sequential Execution & Process Cleanup in Constrained Containers
On a 2-core, 8 GB RAM container, running multiple ORFS flows or an ORFS flow alongside an OpenROAD MCP session can trigger OOM kills.
Always run flows strictly sequentially under a shared lock (`runs/.openroad.lock`) and terminate timed-out runs by process group (`os.killpg`).
