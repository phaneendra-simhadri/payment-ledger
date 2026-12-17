import { NavLink, Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { useAuth } from './context/AuthContext'
import Dashboard from './pages/Dashboard'
import History from './pages/History'
import Login from './pages/Login'
import Register from './pages/Register'
import SendMoney from './pages/SendMoney'

function SignedOut() {
    return (
        <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/register" element={<Register />} />
            <Route path="*" element={<Navigate to="/login" replace />} />
        </Routes>
    )
}

function SignedIn() {
    const { user, logout } = useAuth()
    const navigate = useNavigate()
    const navClass = ({ isActive }) => (isActive ? 'active' : '')

    return (
        <div className="app-shell">
            <header>
                <NavLink className="brand" to="/">ledger<span>/</span></NavLink>
                <nav>
                    <NavLink className={navClass} to="/" end>Overview</NavLink>
                    <NavLink className={navClass} to="/send">Send money</NavLink>
                    <NavLink className={navClass} to="/history">History</NavLink>
                </nav>
                {user && <span className="muted small hide-mobile">{user.email}</span>}
                <button className="quiet-button" onClick={() => { logout(); navigate('/login') }}>Sign out</button>
            </header>
            <main>
                <Routes>
                    <Route path="/" element={<Dashboard />} />
                    <Route path="/send" element={<SendMoney />} />
                    <Route path="/history" element={<History />} />
                    <Route path="*" element={<Navigate to="/" replace />} />
                </Routes>
            </main>
        </div>
    )
}

export default function App() {
    const { token } = useAuth()
    return token ? <SignedIn /> : <SignedOut />
}
