import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { RafiqApp } from './app/RafiqApp'
import '@fontsource/aref-ruqaa/arabic-700.css'
import './styles.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <RafiqApp />
  </StrictMode>,
)
