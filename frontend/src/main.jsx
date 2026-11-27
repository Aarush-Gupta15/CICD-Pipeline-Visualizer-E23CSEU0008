import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import { installDomGuards } from './domGuard.js';
import './styles.css';

installDomGuards();

createRoot(document.getElementById('root')).render(<React.StrictMode><App /></React.StrictMode>);
