import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { AuthProvider } from '../common/auth.jsx';
import { ToastProvider } from '../common/ui.jsx';
import App from './App.jsx';
import './student.css';
import './extra.css';
import '../common/theme.css';

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <ToastProvider>
      <AuthProvider role="learner">
        <BrowserRouter basename="/student"><App /></BrowserRouter>
      </AuthProvider>
    </ToastProvider>
  </StrictMode>
);
