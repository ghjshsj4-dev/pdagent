# CORE_UTILIZATION Trade-offs
`CORE_UTILIZATION` sets the initial target percentage of core area occupied by standard cells during floorplanning (e.g., 40 to 75).
Lower utilization gives cells and wires more breathing room, reducing routing congestion and often improving timing, at the cost of larger die area.
Very high utilization (>75%) can cause placement crowding, long detours, and DRC errors.
