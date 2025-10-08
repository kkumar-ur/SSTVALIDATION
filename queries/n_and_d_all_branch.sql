WITH PMDUE AS (
	SELECT 
		MZEQP#,
		--MAX(CASE WHEN (MZPMD > 0 OR MZPMD2 > 0) THEN 1 ELSE 0 END) AS PMPastDue,
		MAX(MZPMD) AS PMDayDue -- P/M due/overdue
	FROM WSDATA.EQPPMDFL -- Preventative maintenance due/overdue file
	WHERE 
		MZCMP = 'U1'
		AND MZHOW IN ('D', 'M')  -- how to maintain
		--AND MZCLOC = ${branchLoc}
	GROUP BY "MZEQP#" 
),
WO_PARTS_FLAG_LOGIC AS (
	SELECT 
		RSCON#,
		RSLOC,
		RSCMP,
		CASE 
			WHEN N_CNT > 0 THEN 'N' -- some of the parts have not been ordered yet
			WHEN O_CNT > 0 THEN 'O' -- some of the parts are still on order
			WHEN I_CNT > 0 THEN 'I' -- all of the parts are in
		END AS WO_PARTS_FLAG
	FROM (
		SELECT
			RSCON#,
			RSLOC,
			RSCMP,
			SUM(CASE WHEN PARTSFLAG = 'N' THEN 1 ELSE 0 END) AS N_CNT, -- part not ordered yet
			SUM(CASE WHEN PARTSFLAG = 'O' THEN 1 ELSE 0 END) AS O_CNT, -- part is ordered but waiting 
			SUM(CASE WHEN PARTSFLAG = 'I' THEN 1 ELSE 0 END) AS I_CNT  -- part is in
		FROM (
			SELECT 
				RSLOC,
				RSCON#,    --J: CONTRACT #
				RSSEQ#,    --J: LINE #
				RSITEM,    --J: ITEM #
				RSSTKC,    --J: STOCK CLASS
				ILQTOO,    --J: QTY ON ORDER TO VENDOR
				ILQTBO,    --J: QTY ON B/O TO VENDOR
				ILQTOH,    --J: QTY ON HAND
				ILQOWT,    --J: QTY ON OPEN W/O
				RSCMP,
				CASE 
					WHEN SUM(IPRQTY) >= SUM(RSOQTY) OR ILQOWT <= ILQTOH THEN 'I' 			 -- if (sum received on PO >= sum reqd for WO) OR (qty on WO <= qty on hand) then part is in
					WHEN ILQTOO + ILQTBO > 0 AND ILQTOO + ILQTBO + ILQTOH >= ILQOWT THEN 'O' -- if (qty on order + qty on back order > 0) AND (qty on order + qty on back order + qty on hand >= sum req for WO) then part is on order
					ELSE 'N'																 -- part not ordered yet 
				END AS PARTSFLAG
			FROM WSDATA.RASDETFL  -- Sales detail file
			LEFT JOIN WSDATA.PODETLFL  -- PO detail file
				ON IPCMP = RSCMP 
				AND IPCON# = RSCON# 
				AND IPITEM = RSITEM 
				AND IPSTKC = RSSTKC
			LEFT JOIN WSDATA.ITMLOCFL  -- Item location file
				ON ILCMP = RSCMP 
				AND ILITEM = RSITEM 
				AND ILSTKC = RSSTKC 
				AND ILLOC = RSLOC
			WHERE
				RSSTTS = 'OP'  
				AND RSSTKC <> 'MCI' 
				AND RSTYPE = 'WO' 
				AND RSCMP = 'U1'
				--AND RSLOC = ${branchLoc}
			GROUP BY RSLOC, RSCMP, RSCON#, RSSEQ#, RSITEM, RSSTKC, ILQTOO, ILQTBO, ILQTOH, ILQOWT
		)
		GROUP BY RSCON#, RSLOC, RSCMP
	)
),
GPS_LOGIC AS (
	SELECT 
		GIEQP#,
		GICMP,
		GILLAT,
		GILLNG,
		GILRCV,
		RANK() OVER (PARTITION BY GIEQP# ORDER BY GILRCV DESC) AS Rank -- get the most recent gps ping
	FROM WSDATA.GPSSIMFL
	WHERE 
		GICMP = 'U1'
		AND GISTTS = 'A' -- only online gps devices
),
WORKORDER_LOGIC AS (
    SELECT 
        "VHWO#", 
        VHCON#,
        VHCMP, 
        VHLOC, 
        VHDESC, 
        VHEQP#, 
        VHSTTS, 
        VHESTD, 
        RANK() OVER (PARTITION BY VHEQP# ORDER BY "VHWO#" DESC) AS Rank -- get the most recent work order, assumes most recent WO has largest WO number
    FROM WSDATA.WOHEADFL -- work order header file
    WHERE 
    	VHSTTS = 'O' -- include only open work orders
    	AND VHCMP = 'U1' 
    	--AND VHLOC = ${branchLoc}	
)
SELECT 
	TRIM(E."EMEQP#") || CHAR(
		TIMESTAMPDIFF(2, CHAR(CURRENT TIMESTAMP - TIMESTAMP('1970-01-01 00:00:00')))
	) AS DispatchId,
	WO."VHWO#" AS workOrderId,
	E.EMCLOC AS branchId, 
	CASE
		WHEN E.EMSTAT IN ('N', 'Q') THEN 'Minor Repair'
		WHEN E.EMSTAT IN ('D', 'Z') THEN 'Major Repair'
		WHEN E.EMSTAT IN ('R') THEN 'Needs Inspect'
	END AS serviceType,
	E.EMEQP# AS equipmentNumber,
	CCM.ECDESC AS equipmentDescription,
	WO.VHDESC AS complaint,
	E.EMMAKE AS equipmentMake,
	E.EMMODL AS equipmentModel,
	E.EMSER# AS equipmentSerialNum,
	E.EMMIHR AS equipmentMeter,
	GPS.GILLAT AS equipmentLatitude,
	GPS.GILLNG AS equipmentLongitude,
	CCM.ECCATG AS equipmentCat,
	CCM.ECCLAS AS equipmentClass,
	E.EMMODY AS equipmentYear,
	E.EMSTAT AS equipmentStatus,
	  PO.PMDayDue AS PMDue,
	  COALESCE(WPFL.WO_PARTS_FLAG, 'N') AS partsCode -- Parts code defaults to N
FROM (
	SELECT   
		EMCMP,
		EMCLOC,
		EMEQP#,
		EMSTAT,
		EMMAKE,
		EMMODL,
		EMSER#,
		EMMIHR,
		EMMODY,
		EMCATG,
		EMCLAS
	FROM WSDATA.EQPMASFL   -- Equipment master file
	WHERE EMCMP = 'U1'
		--AND EMCLOC = ${branchLoc}
		AND EMDLCD = 'A'
		AND EMTYPE IN ('R', 'S')
		--AND EMCATG >= 100
		AND EMSTAT IN ('N', 'D', 'R', 'Q', 'Z')
) E
LEFT JOIN WORKORDER_LOGIC WO 
	ON (WO.VHCMP = E.EMCMP AND WO.VHEQP# = E.EMEQP# AND WO.VHLOC = E.EMCLOC AND WO.Rank = 1)
LEFT JOIN WO_PARTS_FLAG_LOGIC WPFL 
	ON (WPFL.RSCMP= WO.VHCMP AND WPFL.RSCON# = WO.VHWO# AND WPFL.RSLOC = WO.VHLOC)
LEFT JOIN GPS_LOGIC GPS
	ON (GPS.GICMP = E.EMCMP AND GPS.GIEQP# = E.EMEQP# AND GPS.Rank = 1)
LEFT JOIN WSDATA.EQPCCMFL CCM -- Cat/Class master file
	ON (CCM.ECCMP = E.EMCMP AND CCM.ECCATG = E.EMCATG AND CCM.ECCLAS = E.EMCLAS)
LEFT JOIN PMDUE PO 
	ON PO.MZEQP# = E.EMEQP#

