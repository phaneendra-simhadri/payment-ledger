import { useState } from 'react'
import client, { errorMessage, isUncertain, postMoney } from '../api/client'
import IdempotencyDemo from '../components/IdempotencyDemo'
import { useAuth } from '../context/AuthContext'
import { useIdempotentAction } from '../hooks/useIdempotentAction'
import { useWallet } from '../hooks/useWallet'
import { AMOUNT_PATTERN, formatMoney } from '../money'

const EMPTY_FORM = { email: '', amount: '', description: '' }

export default function SendMoney() {
    const { user } = useAuth()
    const { wallet, loading, refresh } = useWallet()
    const [form, setForm] = useState(EMPTY_FORM)
    const [recipient, setRecipient] = useState(null) // set once the email is resolved: the review step
    const [message, setMessage] = useState(null)
    const { run, reset, busy, retrying } = useIdempotentAction()

    const edit = (field) => (event) => {
        setForm({ ...form, [field]: event.target.value })
        setRecipient(null)
        setMessage(null)
        reset() // an edited payment is a new operation, so it gets a new idempotency key
    }

    const review = async (event) => {
        event.preventDefault()
        setMessage(null)
        if (user && form.email.trim().toLowerCase() === user.email) {
            setMessage({ ok: false, text: 'That is your own email.' })
            return
        }
        try {
            const { data } = await client.get('/recipients', { params: { email: form.email.trim(), currency: wallet.currency } })
            setRecipient(data)
        } catch (err) {
            setMessage({ ok: false, text: errorMessage(err, 'Could not find that person') })
        }
    }

    const send = async () => {
        setMessage(null)
        const body = {
            from_account_id: wallet.account_id,
            to_account_id: recipient.account_id,
            amount: form.amount,
            currency: wallet.currency,
            description: form.description.trim() || null,
        }
        try {
            const { data } = await run((key) => postMoney('/transfers', body, key))
            setMessage({ ok: true, text: `Sent ${formatMoney(data.amount, data.currency)} to ${recipient.name}.`, id: data.transaction_id })
            setForm(EMPTY_FORM)
            setRecipient(null)
            refresh()
        } catch (err) {
            const text = errorMessage(err, 'Transfer failed')
            // Outcome unknown: the key was kept, so pressing the button again cannot pay twice.
            setMessage({ ok: false, text: isUncertain(err) ? `${text} It is safe to retry.` : text })
        }
    }

    if (loading || !wallet) return <p className="muted">Loading your wallet…</p>

    return (
        <>
            <div className="eyebrow">Transfer desk / {wallet.currency}</div>
            <h1>Send money.</h1>
            <p className="muted">Available: {formatMoney(wallet.balance, wallet.currency)}</p>

            <div className="dashboard-grid">
                <div className="panel">
                    <form onSubmit={review}>
                        <label>
                            Recipient email
                            <input type="email" required value={form.email} onChange={edit('email')} placeholder="name@example.com" />
                        </label>
                        <label>
                            Amount ({wallet.currency})
                            <input required inputMode="decimal" pattern={AMOUNT_PATTERN} value={form.amount} onChange={edit('amount')} placeholder="0.00" />
                        </label>
                        <label>
                            Note <span className="muted">optional</span>
                            <input maxLength={140} value={form.description} onChange={edit('description')} />
                        </label>

                        {!recipient && <button className="secondary">Review payment</button>}
                    </form>

                    {recipient && (
                        <div className="review">
                            <p>
                                Pay <strong>{recipient.name}</strong> ({form.email})
                                <br />
                                <span className="big mono">{formatMoney(form.amount, wallet.currency)}</span>
                            </p>
                            <button className="primary" onClick={send} disabled={busy}>
                                {busy ? 'Sending…' : retrying ? 'Retry safely (same idempotency key)' : 'Confirm and send'}
                            </button>
                        </div>
                    )}

                    {message && (
                        <div className={message.ok ? 'success' : 'error'} style={{ marginTop: 16 }}>
                            {message.text}
                            {message.id && <><br /><span className="mono small">{message.id}</span></>}
                        </div>
                    )}
                </div>

                {recipient
                    ? <IdempotencyDemo wallet={wallet} recipient={recipient} onDone={refresh} />
                    : (
                        <div className="panel">
                            <div className="eyebrow">How this is safe</div>
                            <h2>Exactly once</h2>
                            <p className="muted">
                                Each payment carries an idempotency key. If your connection drops, retrying sends the
                                same key and the server returns the original result instead of paying twice.
                                Review a payment to try the live double-send demo.
                            </p>
                        </div>
                    )}
            </div>
        </>
    )
}
