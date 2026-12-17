import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development, Vite forwards /api to the FastAPI server, so the browser talks to one origin
// (exactly like nginx does in the Docker setup) and no CORS is involved.
export default defineConfig({
    plugins: [react()],
    server: {
        port: 5173,
        proxy: { '/api': 'http://localhost:8000' },
    },
})
