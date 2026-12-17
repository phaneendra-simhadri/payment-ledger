import { formatMoney } from '../money'

const LABELS = {
    deposit: () => 'Added money',
    withdrawal: () => 'To your bank',
    payout_reversal: () => 'Returned by your bank',
    transfer: (item) => (item.direction === 'credit' ? `From ${item.counterparty.name}` : `To ${item.counterparty.name}`),
}

// Only withdrawals have a lifecycle; every other entry is final the moment it is written.
const STATUS = {
    pending: { text: 'On its way', className: 'badge pending' },
    settled: { text: 'Settled', className: 'badge settled' },
    failed: { text: 'Returned', className: 'badge failed' },
}

export default function TransactionRow({ item }) {
    const sign = item.direction === 'credit' ? '+' : '−'
    const label = (LABELS[item.type] ?? (() => item.type))(item)
    const status = STATUS[item.status]
    return (
        <div className="row">
            <div className={`row-type ${item.direction}`}>
                <strong>{item.direction === 'credit' ? 'in' : 'out'}</strong>
            </div>
            <div>
                <strong>{label}</strong>
                {status && <span className={status.className}>{status.text}</span>}
                {item.description && <span className="muted"> · {item.description}</span>}
                <br />
                <small className="mono">{item.transaction_id}</small>
            </div>
            <div className="amount-cell">
                <strong className={item.direction}>{sign}{formatMoney(item.amount, item.currency)}</strong>
                {item.balance_after && (
                    <small className="mono" title="Balance after this entry">bal {formatMoney(item.balance_after, item.currency)}</small>
                )}
            </div>
            <small>{new Date(item.created_at).toLocaleString()}</small>
        </div>
    )
}
