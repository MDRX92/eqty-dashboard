-- Candidates for large wallet-to-wallet transfers (no swaps/LP, no mints, no burns).
-- Swaps and liquidity go through the Uniswap v4 PoolManager: transactions in which EQTY moves to or from
-- the PoolManager are excluded. The final threshold (>= 0.25% of supply OR >= $10k) and the pivot per
-- sender are applied in Python (scripts/whales.py) with the daily price.
WITH pm_tx AS (
    SELECT DISTINCT transaction_hash
    FROM base.events
    WHERE address = '0xc71f37d9bf4c5d1e7fe4bccb97e6f30b11b37d29'
      AND event_name = 'Transfer'
      AND (parameters['from'] = '0x498581ff718922c3f8e6a244956af099b2652b2b'
           OR parameters['to'] = '0x498581ff718922c3f8e6a244956af099b2652b2b')
)
SELECT
    block_timestamp AS time,
    transaction_hash AS tx_hash,
    variantElement(parameters['from'], 'String') AS sender,
    variantElement(parameters['to'], 'String') AS recipient,
    toFloat64(variantElement(parameters['value'], 'UInt256')) / 1e18 AS eqty_amount
FROM base.events
WHERE address = '0xc71f37d9bf4c5d1e7fe4bccb97e6f30b11b37d29'
  AND event_name = 'Transfer'
  AND parameters['from'] != '0x0000000000000000000000000000000000000000'   -- no mints
  AND parameters['to']   != '0x0000000000000000000000000000000000000000'   -- no burns
  AND toFloat64(variantElement(parameters['value'], 'UInt256')) / 1e18 >= 100000
  AND NOT (transaction_hash IN (SELECT transaction_hash FROM pm_tx))
ORDER BY time DESC
LIMIT 5000
