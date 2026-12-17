import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { useAuth } from '../context/AuthContext'

export default function Register() {
    const { register } = useAuth()
    const navigate = useNavigate()
    const [form, setForm] = useState({ name: '', email: '', password: '' })
    const [error, setError] = useState('')
    const [busy, setBusy] = useState(false)

    const field = (name) => (event) => setForm({ ...form, [name]: event.target.value })

    const submit = async (event) => {
        event.preventDefault()
        setError('')
        setBusy(true)
        try {
            await register(form)
            navigate('/login', { state: { registered: true, email: form.email } })
        } catch (err) {
            setError(errorMessage(err, 'Unable to create account'))
        } finally {
            setBusy(false)
        }
    }

    return (
        <div className="auth">
            <div className="auth-card">
                <div className="eyebrow">Payment ledger / registration</div>
                <h1>Open your wallet.</h1>
                <p className="muted">You get an INR wallet straight away. Its balance always comes from the ledger.</p>
                <form onSubmit={submit}>
                    <label>Name<input required maxLength={100} autoComplete="name" value={form.name} onChange={field('name')} /></label>
                    <label>Email<input type="email" required autoComplete="email" value={form.email} onChange={field('email')} /></label>
                    <label>
                        Password <span className="muted">at least 8 characters</span>
                        <input type="password" minLength={8} maxLength={72} required autoComplete="new-password"
                            value={form.password} onChange={field('password')} />
                    </label>
                    {error && <div className="error">{error}</div>}
                    <button className="primary" disabled={busy}>{busy ? 'Creating…' : 'Create account'}</button>
                </form>
                <p className="muted">Already registered? <Link className="auth-link" to="/login">Sign in</Link></p>
            </div>
        </div>
    )
}
