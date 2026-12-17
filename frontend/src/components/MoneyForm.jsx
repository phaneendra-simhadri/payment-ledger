import { useState } from 'react'
import { errorMessage, postMoney } from '../api/client'
import { useIdempotentAction } from '../hooks/useIdempotentAction'
import { AMOUNT_PATTERN, formatMoney } from '../money'

const COPY = {
    deposit: { title: 'Add money', hint: 'Simulates a card or bank top-up.', button: 'Add money', path: '/deposits', done: 'Added' },
    withdraw: {
        title: 'Withdraw', hint: 'Sends money to your bank account.', button: 'Withdraw', path: '/withdrawals',
        note: 'The test bank settles payouts after a few seconds, and returns amounts ending in .13.',
    },
}

/** Deposit or withdraw against the user's own wallet. */
export default function MoneyForm({ kind, wallet, onDone }) {
    const copy = COPY[kind]
    const [amount, setAmount] = useState('')
    const [message, setMessage] = useState(null)
    const { run, reset, busy, retrying } = useIdempotentAction()

    const submit = async (event) => {
        event.preventDefault()
        setMessage(null)
        try {
            const body = { account_id: wallet.account_id, amount, currency: wallet.currency }
            await run((key) => postMoney(copy.path, body, key))
            const text = kind === 'withdraw'
                ? `${formatMoney(amount, wallet.currency)} is on its way to your bank.`
                : `${copy.done} ${formatMoney(amount, wallet.currency)}`
            setMessage({ ok: true, text })
            setAmount('')
            onDone()
        } catch (err) {
            setMessage({ ok: false, text: errorMessage(err) })
        }
    }

    return (
        <div className="panel">
            <div className="eyebrow">{copy.hint}</div>
            <h2>{copy.title}</h2>
            {copy.note && <p className="muted small-note">{copy.note}</p>}
            <form onSubmit={submit} className="compact-form">
                <label>
                    Amount ({wallet.currency})
                    <input
                        required inputMode="decimal" pattern={AMOUNT_PATTERN} placeholder="0.00"
                        value={amount} onChange={(e) => { setAmount(e.target.value); reset() }}
                    />
                </label>
                {message && <div className={message.ok ? 'success' : 'error'}>{message.text}</div>}
                <button className={kind === 'deposit' ? 'primary' : 'secondary'} disabled={busy}>
                    {busy ? 'Working…' : retrying ? `Retry ${copy.button.toLowerCase()}` : copy.button}
                </button>
            </form>
        </div>
    )
}
