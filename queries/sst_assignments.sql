SELECT 
    *
FROM (
    SELECT
        a.BranchID,
        a.WorkAssignmentStatus,
        COUNT(*) AS count
    FROM SSTCardView.dbo.SST_TechWorkAssignment a --WITH (NOLOCK)
    GROUP BY a.BranchID, a.WorkAssignmentStatus
) src
PIVOT (
    SUM(count)
    FOR workAssignmentStatus IN ([U], [A], [WIP], [C], [D])
) as pvt
ORDER BY BranchId