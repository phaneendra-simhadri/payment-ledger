import { useState } from 'react'
import { formatMoney } from '../money'

export default function BalanceCard({ wallet }) {
    const [copied, setCopied] = useState(false)

    const copyId = async () => {
        await navigator.clipboard.writeText(wallet.account_id)
        setCopied(true)
        setTimeout(() => setCopied(false), 1500)
    }

    return (
        <div className="panel balance-panel">
            <div>
                <div className="eyebrow">Available balance / {wallet.currency}</div>
                <div className="balance">{formatMoney(wallet.balance, wallet.currency)}</div>
            </div>
            <button className="account-id mono link-button" onClick={copyId} title="Copy wallet id">
                wallet {wallet.account_id} {copied ? '· copied' : ''}
            </button>
        </div>
    )
}
