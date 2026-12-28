// The original prototype, kept as an optional, clearly separate demo (demo.html). It holds synthetic data in memory
// and calls no backend. The real application is src/main.tsx.
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import '@fontsource/aref-ruqaa/arabic-700.css'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
