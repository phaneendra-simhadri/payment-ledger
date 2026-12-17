import { formatMoney } from '../money'

const LABELS = {
    deposit: () => 'Added money',
    withdrawal: () => 'Withdrawal',
    transfer: (item) => (item.direction === 'credit' ? `From ${item.counterparty.name}` : `To ${item.counterparty.name}`),
}

export default function TransactionRow({ item }) {
    const sign = item.direction === 'credit' ? '+' : '−'
    return (
        <div className="row">
            <div className={`row-type ${item.direction}`}>
                <strong>{item.direction === 'credit' ? 'in' : 'out'}</strong>
            </div>
            <div>
                <strong>{LABELS[item.type](item)}</strong>
                {item.description && <span className="muted"> · {item.description}</span>}
                <br />
                <small className="mono">{item.transaction_id}</small>
            </div>
            <div className={item.direction}>
                <strong>{sign}{formatMoney(item.amount, item.currency)}</strong>
            </div>
            <small>{new Date(item.created_at).toLocaleString()}</small>
        </div>
    )
}
