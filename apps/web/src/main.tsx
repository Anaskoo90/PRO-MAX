import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import { App } from './App'
import { applyThemeChoice, readThemeChoice } from './theme/theme'

// Before the first render, so the page never flashes the wrong theme.
applyThemeChoice(readThemeChoice())

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
