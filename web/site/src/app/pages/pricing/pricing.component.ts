import { isPlatformBrowser, NgFor, NgIf } from '@angular/common';
import { Component, OnDestroy, OnInit, PLATFORM_ID, inject } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Subscription, combineLatest } from 'rxjs';

import { whatsappUrl } from '../../core/contact';
import { ShellComponent } from '../../layout/shell/shell.component';
import { Plan } from '../../core/models/plan.model';
import { CheckoutSession, CheckoutStatus, PaymentOrderSession, PaymentOrderStatus, SubscriptionSummary } from '../../core/models/billing.model';
import { PlansService } from '../../core/services/plans.service';
import { appUrl } from '../../core/oauth-url';
import { BillingService } from '../../core/services/billing.service';
import { SessionService } from '../../core/services/session.service';
import { openBoldCheckout, takePendingPayment } from '../../core/bold-checkout';

export interface PlanFeature {
  text: string;
  tag?: string;
  highlight?: boolean;
}

type BillingCycle = 'mensual' | 'trimestral' | 'anual';

interface CycleView {
  monthly: number;
  charge: number;
  old: number | null;
  unit: string;
  ribbon: string;
  text: string;
}

const CHECKOUT_POLL_MS = 3000;
const CHECKOUT_POLL_ATTEMPTS = 40;

@Component({
  selector: 'app-pricing',
  imports: [ShellComponent, RouterLink, NgFor, NgIf],
  templateUrl: './pricing.component.html',
  styleUrl: './pricing.component.scss',
})
export class PricingComponent implements OnInit, OnDestroy {
  private readonly plansService = inject(PlansService);
  private readonly session = inject(SessionService);
  private readonly billing = inject(BillingService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly platformId = inject(PLATFORM_ID);

  get panelUrl(): string {
    return appUrl('/panel');
  }

  private sessionSub?: Subscription;

  plans: Plan[] = [];
  loggedIn = false;
  userEmail = '';
  billingEnabled = false;
  billingSandbox = false;
  subscription: SubscriptionSummary | null = null;
  checkoutLoading = false;
  checkoutError = '';
  checkoutSuccess = '';
  checkoutInfo = '';
  activePlanSlug: string | null = null;

  readonly trialFeatures: string[] = [
    '3 días con todo el plan incluido',
    'Conecta WhatsApp y ve tus chats',
    'La IA responde y te avisa quién quiere comprar',
    'Sin tarjeta de crédito',
  ];

  readonly voiceAddonCop = 500_000;

  readonly voiceAddonFeatures: string[] = [
    'Asesor de IA que contesta llamadas por WhatsApp',
    'Tipo call center: atiende, califica y agenda mientras hablan',
    'Se suma a Normal, Pro o Blindado (+$500.000/mes)',
  ];

  readonly voiceAddonHref = whatsappUrl(
    'Hola, quiero el add-on de Asesor de llamadas (+$500.000/mes) en mi plan Omitel.',
  );

  /** Oferta de la vista previa local. El cobro real del plan pro sigue en el backend. */
  private readonly freeMeta = 1000;
  private readonly replyCap = 20000;
  private readonly packSize = 10000;
  private readonly packPrice = 50000;
  /** Tarifa Meta en COP por mensaje entregado a un número de Colombia. */
  private readonly metaServiceRateUntil2026 = 2.9455;
  private readonly metaServiceRateFrom2027 = 7.3638;
  private readonly metaMarketingRate = 46.0227;
  /** 1 de enero de 2027, 00:00 en Colombia. */
  private readonly metaRateChangeAt = Date.parse('2027-01-01T05:00:00.000Z');
  private readonly metaExampleMessages = 10_000;

  get metaJanuaryRate(): number {
    return this.metaServiceRateFrom2027;
  }

  get metaExampleBill(): number {
    return this.metaBillFor(this.metaExampleMessages);
  }

  get metaExampleBillJanuary(): number {
    return this.metaBillFor(this.metaExampleMessages, true);
  }

  private cyclesFor(monthly: number): Record<BillingCycle, CycleView> {
    const quarterly = Math.round(monthly * 2.7);
    const annual = monthly * 10;
    const quarterlyMonthly = Math.round(quarterly / 3);
    const annualMonthly = Math.round(annual / 12);
    return {
      mensual: {
        monthly,
        charge: monthly,
        old: null,
        unit: '/mes',
        ribbon: 'Facturación mensual',
        text: 'Sin contratos de permanencia · Cancela cuando quieras.',
      },
      trimestral: {
        monthly: quarterlyMonthly,
        charge: quarterly,
        old: monthly * 3,
        unit: '/3 meses',
        ribbon: 'Pago trimestral · Ahorras 10%',
        text: `Equivale a ${this.formatPlain(quarterlyMonthly)}/mes (Ahorras ${this.formatPlain(monthly * 3 - quarterly)} COP).`,
      },
      anual: {
        monthly: annualMonthly,
        charge: annual,
        old: monthly * 12,
        unit: '/año',
        ribbon: 'Pago anual · 2 meses gratis',
        text: `Equivale a ${this.formatPlain(annualMonthly)}/mes (Ahorras ${this.formatPlain(monthly * 2)} COP).`,
      },
    };
  }

  cycle: BillingCycle = 'mensual';
  chatsDay = 50;
  perChat = 4;
  days = 30;
  ads = true;

  get cycleView(): CycleView {
    const monthly = this.subscription?.plan?.price_cop || 300_000;
    return this.cyclesFor(monthly)[this.cycle];
  }

  cycleViewFor(plan: Plan): CycleView {
    return this.cyclesFor(plan.price_cop)[this.cycle];
  }

  get founderCycle(): CycleView {
    return this.cyclesFor(this.subscription?.plan?.price_cop || 200000)[this.cycle];
  }

  replyLimit(plan: Plan): number {
    const raw = plan.features?.['ai_monthly_replies'];
    return typeof raw === 'number' ? raw : 0;
  }

  advisorLimit(plan: Plan): number {
    return plan.max_team_members || 0;
  }

  get keepsLegacyPrice(): boolean {
    const slug = this.subscription?.plan?.slug;
    return slug === 'fundador' || slug === 'actual';
  }

  metaBillFor(messages: number, january = false): number {
    // La tarifa se muestra con dos decimales: el ejemplo usa esa misma cifra.
    const raw = january ? this.metaServiceRateFrom2027 : this.metaServiceRate;
    const rate = Math.round(raw * 100) / 100;
    return Math.max(0, messages - this.freeMeta) * rate;
  }

  get chatsMes(): number {
    return this.chatsDay * this.days;
  }

  get respuestasMes(): number {
    return this.chatsMes * this.perChat;
  }

  get paquetesExtra(): number {
    return this.respuestasMes > this.replyCap
      ? Math.ceil((this.respuestasMes - this.replyCap) / this.packSize)
      : 0;
  }

  get pagoOmitel(): number {
    return Math.round(this.cycleView.monthly + this.paquetesExtra * this.packPrice);
  }

  get metaServiceRate(): number {
    return Date.now() >= this.metaRateChangeAt
      ? this.metaServiceRateFrom2027
      : this.metaServiceRateUntil2026;
  }

  get metaRateGoesUpSoon(): boolean {
    return Date.now() < this.metaRateChangeAt;
  }

  get metaMarketingRateCop(): number {
    return this.metaMarketingRate;
  }

  get metaServiceRateNext(): number {
    return this.metaServiceRateFrom2027;
  }

  get pagoMeta(): number {
    if (this.ads) {
      return 0;
    }
    return Math.round(Math.max(0, this.respuestasMes - this.freeMeta) * this.metaServiceRate);
  }

  get pagoTotal(): number {
    return this.pagoOmitel + this.pagoMeta;
  }

  get omitelNote(): string {
    if (this.paquetesExtra === 0) {
      return 'Cubierto 100% por las 20.000 respuestas incluidas en tu plan.';
    }
    const label = this.paquetesExtra === 1 ? 'paquete adicional' : 'paquetes adicionales';
    return `Incluye ${this.paquetesExtra} ${label} de 10.000 respuestas ($50.000 COP c/u · no vencen).`;
  }

  get metaNote(): string {
    return this.ads
      ? 'Los chats que llegan desde tus anuncios no generan cobro de Meta en este periodo.'
      : `Se debita directo de tu tarjeta en Meta: ${this.formatRate(this.metaServiceRate)} por cada respuesta después de las primeras 1.000.`;
  }

  get offerPlan(): Plan | undefined {
    return this.plans.find((plan) => plan.slug === 'basico') ?? this.plans[0];
  }

  get canActivateOffer(): boolean {
    if (this.checkoutLoading || !this.offerPlan) {
      return false;
    }
    return !this.isCurrentPlan(this.offerPlan);
  }

  get offerCtaLabel(): string {
    if (this.checkoutLoading) {
      return 'Abriendo pago…';
    }
    if (this.offerPlan && this.isCurrentPlan(this.offerPlan)) {
      return 'Plan activo';
    }
    return 'Activar mi bot con soporte →';
  }

  setCycle(cycle: BillingCycle): void {
    this.cycle = cycle;
  }

  setAds(value: boolean): void {
    this.ads = value;
  }

  setChatsDay(value: string): void {
    this.chatsDay = Math.max(0, Number(value) || 0);
  }

  setPerChat(value: string): void {
    this.perChat = Math.max(0, Number(value) || 0);
  }

  setDays(value: string): void {
    const days = Number(value) || 1;
    this.days = Math.min(31, Math.max(1, days));
  }

  formatPlain(value: number): string {
    return `$${String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, '.')}`;
  }

  formatCount(value: number): string {
    return String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  }

  formatRate(value: number): string {
    const [whole, frac] = value.toFixed(2).split('.');
    return `$${whole.replace(/\B(?=(\d{3})+(?!\d))/g, '.')},${frac}`;
  }

  activateOffer(): void {
    if (!this.canActivateOffer) {
      return;
    }
    if (!this.loggedIn) {
      this.router.navigate(['/registro'], { queryParams: { cycle: this.cycle } });
      return;
    }
    if (!this.billingEnabled) {
      const plan = this.offerPlan;
      if (plan) {
        window.open(this.manualActivationUrl(plan), '_blank', 'noopener');
      }
      return;
    }
    this.startOfferOrder();
  }

  private offerConcept(): string {
    if (this.cycle === 'trimestral') return 'subscription_quarterly';
    if (this.cycle === 'anual') return 'subscription_annual';
    return 'subscription_monthly';
  }

  ngOnInit(): void {
    this.plans = this.fallbackPlans();

    if (!isPlatformBrowser(this.platformId)) {
      return;
    }
    window.addEventListener('pageshow', this.onPageShow);
    takePendingPayment();

    this.plansService.listPublicPlans().subscribe({
      next: (plans) => {
        const slugs = new Set(plans.map((plan) => plan.slug));
        if (slugs.has('basico') && slugs.has('pro') && slugs.has('escala')) {
          this.plans = plans;
          this.plansReady = true;
        }
        this.maybeStartPlanCheckout();
      },
    });

    this.sessionSub = combineLatest([
      this.session.user$,
      this.session.subscription$,
      this.session.billingEnabled$,
      this.session.ready$,
    ]).subscribe(([user, subscription, billingEnabled, ready]) => {
      if (!ready) {
        return;
      }
      this.loggedIn = !!user;
      this.userEmail = user?.email ?? '';
      this.subscription = subscription;
      this.billingEnabled = billingEnabled;
      if (this.loggedIn) {
        this.maybeStartPlanCheckout();
      }
    });

    this.billing.getConfig().subscribe({
      next: (cfg) => {
        this.billingSandbox = !!cfg.sandbox;
        this.autoRenewEnabled = !!cfg.auto_renew_enabled;
        this.configLoaded = true;
        this.maybeStartPlanCheckout();
      },
      error: () => {
        this.configLoaded = true;
        this.maybeStartPlanCheckout();
      },
    });

    this.route.queryParamMap.subscribe((params) => {
      if (params.get('checkout') === 'done' || params.get('bold-order-id')) {
        const ref = params.get('ref') || params.get('bold-order-id');
        void this.router.navigate(['/mi-plan'], {
          queryParams: {
            checkout: 'done',
            ref,
            id: params.get('id'),
            'bold-order-id': params.get('bold-order-id'),
            'bold-tx-status': params.get('bold-tx-status'),
          },
          replaceUrl: true,
        });
        return;
      }
      const cycle = params.get('cycle');
      if (cycle === 'mensual' || cycle === 'trimestral' || cycle === 'anual') {
        this.cycle = cycle;
        this.pendingOffer = true;
        this.maybeStartOfferCheckout();
        return;
      }
      const planSlug = params.get('plan');
      if (planSlug) {
        this.pendingPlanSlug = planSlug;
        this.payOnce = params.get('once') === '1';
        this.maybeStartPlanCheckout();
      }
    });
  }

  ngOnDestroy(): void {
    this.sessionSub?.unsubscribe();
    if (isPlatformBrowser(this.platformId)) {
      window.removeEventListener('pageshow', this.onPageShow);
    }
  }

  /** Volver con «atrás» desde Wompi restaura la página congelada con el botón en «Abriendo…». */
  private readonly onPageShow = (event: PageTransitionEvent): void => {
    if (event.persisted) {
      this.checkoutLoading = false;
      this.activePlanSlug = null;
    }
  };

  private pendingPlanSlug: string | null = null;
  private pendingOffer = false;
  /** Pago único en la página de Wompi (PSE, etc.) en vez de guardar la tarjeta para cobro automático. */
  private payOnce = false;
  private autoRenewEnabled = false;
  private configLoaded = false;
  /** El cobro solo abre cuando la API ya publica Básico, Pro y Escala. */
  plansReady = false;

  /** Por defecto se guarda la tarjeta o Nequi con cobro automático (menos bajas por olvido). */
  private goToPlan(planSlug: string): void {
    const plan = this.plans.find((item) => item.slug === planSlug);
    if (plan) {
      this.startPlanOrder(plan);
    }
  }

  private maybeStartOfferCheckout(): void {
    if (!this.pendingOffer || !this.loggedIn || this.checkoutLoading || !this.configLoaded) {
      return;
    }
    if (!this.billingEnabled || !this.canActivateOffer) {
      return;
    }
    this.pendingOffer = false;
    this.startOfferOrder();
  }

  private maybeStartPlanCheckout(): void {
    this.maybeStartOfferCheckout();
    if (!this.plansReady || !this.loggedIn || !this.pendingPlanSlug || this.checkoutLoading || !this.configLoaded) {
      return;
    }
    if (!this.billingEnabled) {
      return;
    }
    const plan = this.plans.find((p) => p.slug === this.pendingPlanSlug);
    if (!plan || this.isCurrentPlan(plan)) {
      return;
    }
    this.pendingPlanSlug = null;
    this.goToPlan(plan.slug);
  }

  formatCop(value: number): string {
    return new Intl.NumberFormat('es-CO', {
      style: 'currency',
      currency: 'COP',
      maximumFractionDigits: 0,
    }).format(value);
  }

  isFeatured(plan: Plan): boolean {
    return plan.slug === 'pro-unrestricted';
  }

  ribbonLabel(plan: Plan): string | null {
    if (plan.slug === 'pro-unrestricted') return 'Sin censura';
    if (plan.slug === 'pro' && this.isSetupFree(plan)) return 'Montaje gratis';
    if (plan.slug === 'blindado') return 'API oficial';
    return null;
  }

  setupFeeCop(plan: Plan): number | null {
    const raw = plan.features?.['setup_fee_cop'];
    return typeof raw === 'number' ? raw : null;
  }

  isSetupFree(plan: Plan): boolean {
    const fee = this.setupFeeCop(plan);
    return fee !== null && fee <= 0;
  }

  isSetupOptional(plan: Plan): boolean {
    return !!plan.features?.['setup_fee_optional'];
  }

  showSetupFee(plan: Plan): boolean {
    const label = plan.features?.['setup_fee_label'];
    return typeof label === 'string' && !!label.trim();
  }

  setupFeeLabel(plan: Plan): string {
    const label = plan.features?.['setup_fee_label'];
    if (typeof label === 'string' && label.trim()) return label;
    const fee = this.setupFeeCop(plan);
    if (fee === null) return 'Según operación';
    return fee <= 0 ? 'Gratis en promoción' : this.formatCop(fee);
  }

  planExtraNote(plan: Plan): string | null {
    if (plan.slug === 'blindado') {
      return 'A partir de 1.000 chats/día: costos por mensaje adicionales (Meta).';
    }
    return null;
  }

  featuresFor(plan: Plan): PlanFeature[] {
    if (plan.slug === 'blindado') return this.featuresBlindado;
    if (plan.slug === 'pro-unrestricted') return this.featuresPro;
    return this.featuresNormal;
  }

  get founderCta(): string {
    if (this.loggedIn && !this.billingEnabled) {
      return 'Renovar por WhatsApp';
    }
    return 'Renovar plan Fundador';
  }

  get canRenewFounder(): boolean {
    return this.plansReady && !this.checkoutLoading;
  }

  onFounderSelect(): void {
    if (!this.canRenewFounder) return;
    if (!this.billingEnabled) {
      window.open(
        whatsappUrl(
          `Hola, quiero renovar el plan Fundador de Omitel (${this.formatCop(this.founderCycle.charge)}).${this.userEmail ? ' Mi cuenta es ' + this.userEmail + '.' : ''} ¿Cómo pago?`,
        ),
        '_blank',
        'noopener',
      );
      return;
    }
    this.startFounderOrder();
  }

  ctaLabel(plan: Plan): string {
    if (this.subscription?.is_paid && this.subscription.plan.slug === plan.slug) {
      return 'Plan activo';
    }
    if (this.loggedIn && !this.billingEnabled) {
      return 'Activar por WhatsApp';
    }
    if (this.loggedIn) {
      return this.subscription?.is_trial ? 'Activar plan' : 'Cambiar a este plan';
    }
    return 'Elegir plan';
  }

  isCurrentPlan(plan: Plan): boolean {
    return (
      !!this.subscription?.is_paid && this.subscription.plan.slug === plan.slug
    );
  }

  canSelectPlan(plan: Plan): boolean {
    if (!this.plansReady || this.checkoutLoading) return false;
    if (this.isCurrentPlan(plan)) return false;
    return true;
  }

  onPlanSelect(plan: Plan): void {
    if (!this.canSelectPlan(plan)) return;

    if (!this.loggedIn) {
      this.router.navigate(['/registro'], { queryParams: { plan: plan.slug, cycle: this.cycle } });
      return;
    }

    if (!this.billingEnabled) {
      window.open(this.manualActivationUrl(plan), '_blank', 'noopener');
      return;
    }

    this.startPlanOrder(plan);
  }

  private manualActivationUrl(plan: Plan): string {
    const account = this.userEmail ? ` Mi cuenta es ${this.userEmail}.` : '';
    let setup = '';
    if (this.showSetupFee(plan)) {
      setup = this.isSetupOptional(plan)
        ? ` Montaje: ${this.setupFeeLabel(plan)}.`
        : ` + ${this.setupFeeLabel(plan)} de montaje.`;
    }
    return whatsappUrl(
      `Hola, quiero activar el plan ${plan.name} de Omitel (${this.formatCop(plan.price_cop)}/mes).${setup}${account} ¿Cómo pago?`,
    );
  }

  private startOfferOrder(): void {
    const plan = this.offerPlan;
    if (plan) {
      this.startPlanOrder(plan);
    }
  }

  private startFounderOrder(): void {
    if (!this.plansReady) {
      this.checkoutError = 'Los planes se están actualizando. Intenta de nuevo en un momento.';
      return;
    }
    this.checkoutError = '';
    this.checkoutSuccess = '';
    this.checkoutLoading = true;
    const slug = this.subscription?.plan?.slug === 'actual' ? 'actual' : 'fundador';
    this.activePlanSlug = 'fundador';
    this.billing.createOrder(this.offerConcept(), slug).subscribe({
      next: (session) => {
        void this.openPayment(session).catch((err: Error) => {
          this.checkoutLoading = false;
          this.activePlanSlug = null;
          this.checkoutError = err.message || 'No pudimos abrir el pago. Intenta de nuevo.';
        });
      },
      error: (err) => {
        this.checkoutLoading = false;
        this.activePlanSlug = null;
        this.checkoutError = err?.error?.detail || 'No pudimos iniciar el pago. Intenta de nuevo.';
      },
    });
  }

  private startPlanOrder(plan: Plan): void {
    if (!this.plansReady) {
      this.checkoutError = 'Los planes se están actualizando. Intenta de nuevo en un momento.';
      return;
    }
    this.checkoutError = '';
    this.checkoutSuccess = '';
    this.checkoutLoading = true;
    this.activePlanSlug = plan.slug;
    this.billing.createOrder(this.offerConcept(), plan.slug).subscribe({
      next: (session) => {
        void this.openPayment(session).catch((err: Error) => {
          this.checkoutLoading = false;
          this.activePlanSlug = null;
          this.checkoutError = err.message || 'No pudimos abrir el pago. Intenta de nuevo.';
        });
      },
      error: (err) => {
        this.checkoutLoading = false;
        this.activePlanSlug = null;
        this.checkoutError = err?.error?.detail || 'No pudimos iniciar el pago. Intenta de nuevo.';
      },
    });
  }

  private async startCheckout(planSlug: string): Promise<void> {
    this.checkoutError = '';
    this.checkoutSuccess = '';
    this.checkoutLoading = true;
    this.activePlanSlug = planSlug;

    this.billing.createCheckout(planSlug).subscribe({
      next: (session) => {
        void this.openPayment(session).catch((err: Error) => {
          this.checkoutLoading = false;
          this.activePlanSlug = null;
          this.checkoutError = err.message || 'No pudimos abrir el pago. Intenta de nuevo.';
        });
      },
      error: (err) => {
        this.checkoutLoading = false;
        this.activePlanSlug = null;
        this.checkoutError =
          err?.error?.detail || 'No pudimos iniciar el pago. Intenta de nuevo.';
      },
    });
  }

  private async openPayment(session: CheckoutSession | PaymentOrderSession): Promise<void> {
    const amountCop = 'amount_cop' in session && session.amount_cop
      ? session.amount_cop
      : Math.round(session.amount_in_cents / 100);
    if (session.provider !== 'bold') {
      throw new Error('El pago en línea no está disponible en este momento.');
    }
    await openBoldCheckout({
      orderId: session.reference,
      amountCop,
      currency: session.currency,
      apiKey: session.public_key,
      integritySignature: session.integrity_signature,
      description: session.description || ('plan_name' in session ? session.plan_name : session.label),
      redirectionUrl: session.redirect_url,
      customerEmail: session.customer_email,
      customerName: session.customer_name,
    });
    this.checkoutLoading = false;
    this.activePlanSlug = null;
    takePendingPayment();
    void this.router.navigate(['/mi-plan'], {
      queryParams: { checkout: 'done', ref: session.reference },
      replaceUrl: true,
    });
  }

  private finishCheckoutReturn(reference: string, wompiTransactionId: string | null): void {
    takePendingPayment();
    if (reference.startsWith('ord-')) {
      this.pollOrder(reference);
      return;
    }
    if (wompiTransactionId) {
      this.confirmCheckout(reference, wompiTransactionId);
      return;
    }
    this.pollCheckout(reference);
  }

  private confirmCheckout(reference: string, transactionId: string): void {
    this.checkoutInfo = 'Confirmando tu pago…';
    this.billing.syncCheckout(reference, transactionId).subscribe({
      next: (status) => {
        if (!this.showCheckoutResult(status)) this.pollCheckout(reference);
      },
      error: () => this.pollCheckout(reference),
    });
  }

  private pollCheckout(reference: string, attempt = 0): void {
    this.checkoutInfo = 'Confirmando tu pago…';
    this.billing.getCheckoutStatus(reference).subscribe({
      next: (status) => {
        if (this.showCheckoutResult(status)) return;
        if (attempt < CHECKOUT_POLL_ATTEMPTS) {
          window.setTimeout(() => this.pollCheckout(reference, attempt + 1), CHECKOUT_POLL_MS);
          return;
        }
        this.checkoutInfo =
          'Si ya pagaste, tu plan se activa apenas Bold lo confirme. Si cerraste el pago, puedes intentarlo de nuevo.';
      },
      error: () => {
        this.checkoutInfo = '';
        this.checkoutError = 'No pudimos consultar tu pago. Recarga la página en un momento.';
      },
    });
  }

  private pollOrder(reference: string, attempt = 0): void {
    this.checkoutInfo = 'Confirmando tu pago…';
    this.billing.getOrderStatus(reference).subscribe({
      next: (status) => {
        if (this.showOrderResult(status)) return;
        if (attempt < CHECKOUT_POLL_ATTEMPTS) {
          window.setTimeout(() => this.pollOrder(reference, attempt + 1), CHECKOUT_POLL_MS);
          return;
        }
        this.checkoutInfo =
          'Si ya pagaste, tu plan se activa apenas Bold lo confirme. Si cerraste el pago, puedes intentarlo de nuevo.';
      },
      error: () => {
        this.checkoutInfo = '';
        this.checkoutError = 'No pudimos consultar tu pago. Recarga la página en un momento.';
      },
    });
  }

  private showOrderResult(status: PaymentOrderStatus): boolean {
    if (status.status === 'approved') {
      this.checkoutInfo = '';
      this.checkoutSuccess = '¡Listo! Tu plan está activo.';
      this.session.refreshSubscription();
      this.session.refresh();
      return true;
    }
    if (status.status === 'declined') {
      this.checkoutInfo = '';
      this.checkoutError = `El pago no fue aprobado${status.failure_reason ? ': ' + status.failure_reason : ''}. Puedes intentarlo de nuevo.`;
      return true;
    }
    return false;
  }

  /** true si el pago ya terminó (aprobado o rechazado). */
  private showCheckoutResult(status: CheckoutStatus): boolean {
    if (status.status === 'approved') {
      this.checkoutInfo = '';
      this.checkoutSuccess = `¡Listo! Tu ${status.plan_name || 'plan'} está activo.`;
      this.session.refreshSubscription();
      this.session.refresh();
      return true;
    }
    if (status.status === 'declined' || status.status === 'error') {
      this.checkoutInfo = '';
      this.checkoutError = `El pago no fue aprobado${status.failure_reason ? ': ' + status.failure_reason : ''}. Puedes intentarlo de nuevo.`;
      return true;
    }
    return false;
  }

  readonly featuresNormal: PlanFeature[] = [
    { text: 'Panel de chats en tiempo real' },
    { text: 'IA que saluda, responde y conoce tus productos' },
    { text: 'Respuestas de IA ilimitadas', highlight: true },
    { text: 'Te avisa quién quiere comprar — tú cierras' },
    { text: 'Catálogo, atajos y citas' },
    { text: 'Hasta 5 usuarios · 1 WhatsApp' },
    { text: 'Montaje gratis en promoción', highlight: true, tag: 'Promo' },
  ];

  readonly featuresPro: PlanFeature[] = [
    { text: 'Todo lo del plan Normal' },
    { text: 'IA sin censura al responder', highlight: true },
    { text: 'Vende con el tono y el contenido que tu negocio necesita' },
    { text: 'Hasta 15 usuarios · 1 WhatsApp' },
    { text: 'Montaje con nosotros opcional ($400.000 pago único)', highlight: true, tag: 'Opcional' },
  ];

  readonly featuresBlindado: PlanFeature[] = [
    { text: 'API oficial de WhatsApp (Meta)', highlight: true },
    { text: 'Más estable y seguro para alto volumen' },
    { text: '$2.600.000 /mes del plan' },
    { text: 'Desde 1.000 chats/día: costos por mensaje adicionales', highlight: true },
    { text: 'Hasta 50 usuarios' },
    { text: 'Soporte prioritario' },
  ];

  private fallbackPlans(): Plan[] {
    const base = {
      trial_bait_limit: 10,
      daily_bait_limit: 100,
      is_active: true,
      is_public: true,
      price_usd_cents: null,
    };
    return [
      {
        ...base,
        id: 'basico',
        slug: 'basico',
        name: 'Básico',
        description: 'La IA atiende tu WhatsApp, agenda citas y te avisa cuando alguien quiere comprar.',
        price_cop: 300_000,
        max_team_members: 2,
        features: { ai_monthly_replies: 20_000, official_whatsapp_api: true, google_calendar: false, shopify: false, site_connection: false, quotes: false },
        sort_order: 0,
      },
      {
        ...base,
        id: 'pro',
        slug: 'pro',
        name: 'Pro',
        description: 'Todo lo de Básico, más Google Calendar, tu página, el cotizador y los recibos.',
        price_cop: 369_000,
        max_team_members: 5,
        features: { ai_monthly_replies: 32_000, official_whatsapp_api: true, google_calendar: true, shopify: false, site_connection: true, quotes: true },
        sort_order: 1,
      },
      {
        ...base,
        id: 'escala',
        slug: 'escala',
        name: 'Escala',
        description: 'Todo lo de Pro, más conectar Shopify y Siigo, y más cupo para el equipo.',
        price_cop: 459_000,
        max_team_members: 10,
        features: { ai_monthly_replies: 45_000, official_whatsapp_api: true, google_calendar: true, shopify: true, siigo: true, site_connection: true, quotes: true },
        sort_order: 2,
      },
    ];
  }
}
