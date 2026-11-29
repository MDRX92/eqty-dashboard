-- Closing prices per UTC day, exact on-chain: the pool price right after the last swap of the day.
--   k = 'eqty': main ETH/EQTY Uniswap v4 pool (sqrtPriceX96 = sqrt(EQTY per ETH) * 2^96)
--   k = 'eth' : Uniswap v3 WETH/USDC 0.05% pool (sqrtPriceX96^2 * 1e12 = USDC per WETH)
-- A pool's price only changes through swaps, so on a day without swaps the previous close still holds.
-- Order of swaps: block_number, then the transaction's position in the block (transaction_index, from
-- base.transactions; in base.events log_index counts within a transaction only), then log_index.
-- Placeholders {start} and {end} (UTC 'YYYY-MM-DD HH:MM:SS') are filled in by scripts/performance.py.
WITH sw AS (
    SELECT 'eqty' AS k, toDate(block_timestamp) AS d, block_number AS bn, transaction_hash AS tx,
           log_index AS li, block_timestamp AS ts,
           toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')) AS sp
    FROM base.events
    WHERE address = '0x498581ff718922c3f8e6a244956af099b2652b2b'
      AND event_name = 'Swap'
      AND parameters['id'] = unhex('b2f142b923e23ade711c816a543bf1443f3f911fd2effbe9a417ae94bb8f8f25')
      AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
    UNION ALL
    SELECT 'eth' AS k, toDate(block_timestamp) AS d, block_number AS bn, transaction_hash AS tx,
           log_index AS li, block_timestamp AS ts,
           toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')) AS sp
    FROM base.events
    WHERE address = '0xd0b53d9277642d899df5c87a3966a349a798f224'
      AND event_name = 'Swap'
      AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
),
lastblk AS (
    SELECT k, d, max(bn) AS bn FROM sw GROUP BY k, d
),
fin AS (
    SELECT sw.k AS k, sw.d AS d, sw.bn AS bn, sw.tx AS tx, sw.li AS li, sw.ts AS ts, sw.sp AS sp
    FROM sw INNER JOIN lastblk ON sw.k = lastblk.k AND sw.d = lastblk.d AND sw.bn = lastblk.bn
),
txi AS (
    SELECT transaction_hash AS tx, transaction_index AS ti
    FROM base.transactions
    WHERE `timestamp` >= toDateTime('{start}') - INTERVAL 1 DAY AND `timestamp` < toDateTime('{end}') + INTERVAL 1 DAY  -- margin: column is in server time
      AND block_number IN (SELECT bn FROM fin)
      AND transaction_hash IN (SELECT tx FROM fin)
)
SELECT fin.k AS k,
       toString(fin.d) AS date,
       argMax(fin.sp, toUInt64(txi.ti) * 100000 + toUInt64(fin.li)) AS sqrt_price,
       toString(max(fin.ts)) AS last_swap,
       count() AS swaps_in_last_block,
       countIf(txi.tx != '') AS ordered
FROM fin LEFT JOIN txi ON fin.tx = txi.tx
GROUP BY fin.k, fin.d
