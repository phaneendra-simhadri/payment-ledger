import { useState } from 'react'
import { v4 as uuid } from 'uuid'
import { errorMessage, postMoney } from '../api/client'
import { formatMoney } from '../money'

/**
 * Sends the SAME payment twice at the same moment with ONE idempotency key, the way a
 * double-click or an automatic retry would. The server creates one transaction and replays it.
 */
export default function IdempotencyDemo({ wallet, recipient, onDone }) {
    const [results, setResults] = useState([])
    const [running, setRunning] = useState(false)
    const [error, setError] = useState('')
    const amount = '1.00'

    const run = async () => {
        setRunning(true)
        setError('')
        setResults([])
        const key = uuid()
        const body = {
            from_account_id: wallet.account_id,
            to_account_id: recipient.account_id,
            amount,
            currency: wallet.currency,
            description: 'Idempotency demo',
        }
        try {
            setResults(await Promise.all([postMoney('/transfers', body, key), postMoney('/transfers', body, key)]))
            onDone()
        } catch (err) {
            setError(errorMessage(err))
        } finally {
            setRunning(false)
        }
    }

    return (
        <div className="panel">
            <div className="eyebrow">Live proof</div>
            <h2>Double-send protection</h2>
            <p className="muted">
                Fires two identical {formatMoney(amount, wallet.currency)} payments to {recipient.name} at once,
                with one idempotency key. Only one moves money.
            </p>
            <button className="secondary" disabled={running} onClick={run}>
                {running ? 'Sending twice…' : 'Send twice at once'}
            </button>
            {error && <div className="error" style={{ marginTop: 16 }}>{error}</div>}
            {results.length > 0 && (
                <>
                    <div className="account-strip">
                        {results.map((result, index) => (
                            <div className="account-chip" key={index}>
                                request {index + 1} → {result.replayed ? 'replayed' : 'created'}
                                <br />
                                <strong>{result.data.transaction_id.slice(0, 18)}…</strong>
                            </div>
                        ))}
                    </div>
                    <p className="muted small">
                        {results[0].data.transaction_id === results[1].data.transaction_id
                            ? 'Same transaction id: the money moved exactly once.'
                            : 'Different ids: this should never happen.'}
                    </p>
                </>
            )}
        </div>
    )
}
