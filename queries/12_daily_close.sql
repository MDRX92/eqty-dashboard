-- Closing prices per UTC day, exact on-chain: the pool price right after the last swap of the day.
--   k = 'eqty': main ETH/EQTY Uniswap v4 pool (sqrtPriceX96 = sqrt(EQTY per ETH) * 2^96)
--   k = 'eth' : Uniswap v3 WETH/USDC 0.05% pool (sqrtPriceX96^2 * 1e12 = USDC per WETH)
-- A pool's price only changes through swaps, so on a day without swaps the previous close still holds.
-- Placeholders {start} and {end} (UTC 'YYYY-MM-DD HH:MM:SS') are filled in by scripts/performance.py.
SELECT 'eqty' AS k,
       toString(toDate(block_timestamp)) AS date,
       argMax(toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')),
              toUInt64(toUnixTimestamp(block_timestamp)) * 100000 + toUInt64(log_index)) AS sqrt_price,
       toString(max(block_timestamp)) AS last_swap
FROM base.events
WHERE address = '0x498581ff718922c3f8e6a244956af099b2652b2b'
  AND event_name = 'Swap'
  AND parameters['id'] = unhex('b2f142b923e23ade711c816a543bf1443f3f911fd2effbe9a417ae94bb8f8f25')
  AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
GROUP BY date
UNION ALL
SELECT 'eth' AS k,
       toString(toDate(block_timestamp)) AS date,
       argMax(toFloat64(variantElement(parameters['sqrtPriceX96'], 'UInt256')),
              toUInt64(toUnixTimestamp(block_timestamp)) * 100000 + toUInt64(log_index)) AS sqrt_price,
       toString(max(block_timestamp)) AS last_swap
FROM base.events
WHERE address = '0xd0b53d9277642d899df5c87a3966a349a798f224'
  AND event_name = 'Swap'
  AND block_timestamp >= '{start}' AND block_timestamp < '{end}'
GROUP BY date
