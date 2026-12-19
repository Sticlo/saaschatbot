export interface BoldSale {
  orderId: string;
  amountCop: number;
  currency: string;
  apiKey: string;
  integritySignature: string;
  description: string;
  redirectionUrl: string;
  customerEmail?: string;
  customerName?: string;
}

interface BoldCheckoutInstance {
  open(): void;
}

interface BoldCheckoutConstructor {
  new (config: Record<string, string>): BoldCheckoutInstance;
}

declare global {
  interface Window {
    BoldCheckout?: BoldCheckoutConstructor;
  }
}

const BOLD_SCRIPT = 'https://checkout.bold.co/library/boldPaymentButton.js';
const PENDING_KEY = 'omitel_pending_pay';

function loadBoldScript(): Promise<void> {
  if (window.BoldCheckout) {
    return Promise.resolve();
  }
  const existing = document.querySelector(`script[src="${BOLD_SCRIPT}"]`);
  if (existing) {
    return waitForBold();
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = BOLD_SCRIPT;
    script.onload = () => waitForBold().then(resolve, reject);
    script.onerror = () => reject(new Error('No pudimos cargar el pago de Bold.'));
    document.head.appendChild(script);
  });
}

function waitForBold(): Promise<void> {
  if (window.BoldCheckout) {
    return Promise.resolve();
  }
  return new Promise((resolve, reject) => {
    const started = Date.now();
    const timer = window.setInterval(() => {
      if (window.BoldCheckout) {
        window.clearInterval(timer);
        resolve();
        return;
      }
      if (Date.now() - started > 8000) {
        window.clearInterval(timer);
        reject(new Error('No pudimos cargar el pago de Bold.'));
      }
    }, 50);
  });
}

export function rememberPendingPayment(reference: string): void {
  sessionStorage.setItem(PENDING_KEY, reference);
}

export function takePendingPayment(): string | null {
  const reference = sessionStorage.getItem(PENDING_KEY);
  if (reference) {
    sessionStorage.removeItem(PENDING_KEY);
  }
  return reference;
}

function checkoutClosed(): Promise<void> {
  return new Promise((resolve) => {
    const started = Date.now();
    let seen = false;
    const timer = window.setInterval(() => {
      const open = document.querySelector('bold-embedded-checkout, #boldEmbeddedCheckout');
      if (open) {
        seen = true;
      }
      if (seen && !open) {
        window.clearInterval(timer);
        resolve();
        return;
      }
      if (!seen && Date.now() - started > 8000) {
        window.clearInterval(timer);
        resolve();
        return;
      }
      if (Date.now() - started > 15 * 60 * 1000) {
        window.clearInterval(timer);
        resolve();
      }
    }, 400);
  });
}

/** Abre el botón de pagos de Bold. El monto va en pesos. Bold rechaza redirection-url http. */
export async function openBoldCheckout(sale: BoldSale): Promise<void> {
  await loadBoldScript();
  if (!window.BoldCheckout) {
    throw new Error('No pudimos cargar el pago de Bold.');
  }
  rememberPendingPayment(sale.orderId);
  const config: Record<string, string> = {
    orderId: sale.orderId,
    currency: sale.currency || 'COP',
    amount: String(sale.amountCop),
    apiKey: sale.apiKey,
    integritySignature: sale.integritySignature,
    description: sale.description.slice(0, 100),
    renderMode: 'embedded',
  };
  if (sale.redirectionUrl.startsWith('https://')) {
    config['redirectionUrl'] = sale.redirectionUrl;
  }
  if (sale.customerEmail) {
    config['customerData'] = JSON.stringify({
      email: sale.customerEmail,
      fullName: sale.customerName || sale.customerEmail,
    });
  }
  const checkout = new window.BoldCheckout(config);
  checkout.open();
  await checkoutClosed();
}
