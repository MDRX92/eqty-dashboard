-- Closing prices per UTC day, on-chain: the pool price right after the last swap of the day.
-- A pool's price only changes through swaps, so a day without swaps keeps the previous close.
--
-- k = 'eqty': every swap in the LAST BLOCK of each day in the main ETH/EQTY Uniswap v4 pool.
--   In base.events log_index counts within a transaction, so swaps from different transactions in
--   one block can't be ordered by it. scripts/performance.py orders them exactly instead: from each
--   swap's post-swap price, output amount and liquidity it derives the pre-swap price; the last swap
--   is the one no other swap in that block starts from.
--   sqrtPriceX96 = sqrt(EQTY per ETH) * 2^96; amount0/amount1 = ETH/EQTY delta of the swapper (raw units).
-- k = 'eth': Uniswap v3 WETH/USDC 0.05% pool, last swap per day by block and log index
--   (sqrtPriceX96^2 * 1e12 = USDC per WETH; within one block the price differs by far less than 0.01%).
-- Placeholders {start} and {end} (UTC 'YYYY-MM-DD HH:MM:SS') are filled in by scripts/performance.py.
WITH e AS (
    SELECT toDate(block_timestamp) AS d, block_number AS bn, transaction_hash AS tx, log_index AS li,
           block_timestamp AS ts,
           toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')) AS sp,
           toFloat64(variantElement(parameters['amount0'], 'Int256')) AS a0,
           toFloat64(variantElement(parameters['amount1'], 'Int256')) AS a1,
           toFloat64(variantElement(parameters['liquidity'], 'UInt256')) AS liq
    FROM base.events
    WHERE address = '0x498581ff718922c3f8e6a244956af099b2652b2b'
      AND event_name = 'Swap'
      AND parameters['id'] = unhex('b2f142b923e23ade711c816a543bf1443f3f911fd2effbe9a417ae94bb8f8f25')
      AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
),
lb AS (
    SELECT d, max(bn) AS bn FROM e GROUP BY d
)
SELECT 'eqty' AS k, toString(e.d) AS date, e.tx AS tx, toFloat64(e.li) AS li, toString(e.ts) AS last_swap,
       e.sp AS sqrt_price, e.a0 AS amount0, e.a1 AS amount1, e.liq AS liquidity
FROM e INNER JOIN lb ON e.d = lb.d AND e.bn = lb.bn
UNION ALL
SELECT 'eth' AS k, toString(toDate(block_timestamp)) AS date, '' AS tx, toFloat64(0) AS li,
       toString(max(block_timestamp)) AS last_swap,
       argMax(toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')),
              toUInt64(block_number) * 100000 + toUInt64(log_index)) AS sqrt_price,
       toFloat64(0) AS amount0, toFloat64(0) AS amount1, toFloat64(0) AS liquidity
FROM base.events
WHERE address = '0xd0b53d9277642d899df5c87a3966a349a798f224'
  AND event_name = 'Swap'
  AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
GROUP BY date
