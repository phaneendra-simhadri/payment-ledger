import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { useAuth } from '../context/AuthContext'

export default function Login() {
    const { login } = useAuth()
    const navigate = useNavigate()
    const location = useLocation()
    const [form, setForm] = useState({ email: location.state?.email ?? '', password: '' })
    const [error, setError] = useState('')
    const [busy, setBusy] = useState(false)

    const submit = async (event) => {
        event.preventDefault()
        setError('')
        setBusy(true)
        try {
            await login(form.email, form.password)
            navigate('/')
        } catch (err) {
            setError(errorMessage(err, 'Unable to sign in'))
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="auth">
            <div className="auth-card">
                <div className="eyebrow">Payment ledger / sign in</div>
                <h1>Move money with a paper trail.</h1>
                {location.state?.registered && <div className="success">Account created. Sign in to continue.</div>}
                <form onSubmit={submit}>
                    <label>
                        Email
                        <input type="email" autoComplete="email" required value={form.email}
                            onChange={(e) => setForm({ ...form, email: e.target.value })} />
                    </label>
                    <label>
                        Password
                        <input type="password" autoComplete="current-password" required value={form.password}
                            onChange={(e) => setForm({ ...form, password: e.target.value })} />
                    </label>
                    {error && <div className="error">{error}</div>}
                    <button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
                </form>
                <p className="muted">New here? <Link className="auth-link" to="/register">Create an account</Link></p>
            </div>
        </div>
    )
}
