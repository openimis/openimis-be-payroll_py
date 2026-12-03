import uuid
from datetime import date
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from core.test_helpers import LogInHelper
from individual.models import Individual
from payroll.financial_events import payment_point_reconciled, payroll_disbursed
from payroll.models import (
    BenefitConsumption, BenefitConsumptionStatus, Payroll, PayrollBenefitConsumption,
    PayrollStatus,
)
from payroll.strategies import StrategyOnlinePayment
from payroll.tasks import send_request_to_reconcile
from payroll.tests.helpers import PaymentPointHelper


class PayrollFinancialEventsTest(TestCase):
    """payroll_disbursed and payment_point_reconciled carry the payroll and the benefits moved."""

    @classmethod
    def setUpTestData(cls):
        cls.user = LogInHelper().get_or_create_user_api(username='payroll_events_user')
        cls.individual = Individual(first_name='Events', last_name='Payroll', dob='1990-01-01')
        cls.individual.save(username=cls.user.username)
        cls.payment_point = PaymentPointHelper().get_or_create_payment_point_api()

    def setUp(self):
        self.gateway = mock.Mock()
        StrategyOnlinePayment.PAYMENT_GATEWAY = self.gateway
        self.addCleanup(setattr, StrategyOnlinePayment, 'PAYMENT_GATEWAY', None)
        self.disbursed = self._record(payroll_disbursed)
        self.reconciled = self._record(payment_point_reconciled)

    def _record(self, signal):
        events = []
        uid = f'test_{signal.__class__.__name__}_{id(events)}'
        signal.connect(lambda sender, **kwargs: events.append(kwargs), weak=False, dispatch_uid=uid)
        self.addCleanup(signal.disconnect, dispatch_uid=uid)
        return events

    def _payroll(self, status):
        payroll = Payroll(name=f'P-{uuid.uuid4().hex[:6]}', status=status, payment_point=self.payment_point,
                          payment_method='StrategyOnlinePayment', json_ext={})
        payroll.save(username=self.user.username)
        return payroll

    def _benefit(self, status, payroll, amount):
        benefit = BenefitConsumption(
            individual=self.individual, code=f'BEN-{uuid.uuid4().hex[:8]}',
            amount=amount, type='Cash Transfer', status=status, date_due=date(2026, 10, 1),
            json_ext={})
        benefit.save(username=self.user.username)
        PayrollBenefitConsumption(payroll=payroll, benefit=benefit).save(username=self.user.username)
        return benefit

    def test_payment_sent_to_gateway_sends_payroll_disbursed(self):
        payroll = self._payroll(PayrollStatus.APPROVE_FOR_PAYMENT)
        paid = self._benefit(BenefitConsumptionStatus.ACCEPTED, payroll, 1000)
        refused = self._benefit(BenefitConsumptionStatus.ACCEPTED, payroll, 500)
        self.gateway.send_payment.side_effect = lambda code, amount: code == paid.code

        StrategyOnlinePayment.make_payment_for_payroll(payroll, self.user)

        self.assertEqual(len(self.disbursed), 1)
        event = self.disbursed[0]
        self.assertEqual(event['payroll'].pk, payroll.pk)
        self.assertEqual([b.pk for b in event['benefits']], [paid.pk])
        self.assertEqual(event['amount'], Decimal('1000'))
        self.assertEqual(event['user'], self.user)
        self.assertEqual(event['date'], date.today())
        self.assertNotIn(refused.pk, [b.pk for b in event['benefits']])

    def test_payment_refused_for_every_benefit_sends_nothing(self):
        payroll = self._payroll(PayrollStatus.APPROVE_FOR_PAYMENT)
        self._benefit(BenefitConsumptionStatus.ACCEPTED, payroll, 1000)
        self.gateway.send_payment.return_value = False

        StrategyOnlinePayment.make_payment_for_payroll(payroll, self.user)

        self.assertEqual(self.disbursed, [])

    def test_reconciliation_sends_payment_point_reconciled(self):
        payroll = self._payroll(PayrollStatus.APPROVE_FOR_PAYMENT)
        reconciled = self._benefit(BenefitConsumptionStatus.APPROVE_FOR_PAYMENT, payroll, 300)
        self._benefit(BenefitConsumptionStatus.APPROVE_FOR_PAYMENT, payroll, 200)
        self.gateway.reconcile.side_effect = lambda code, amount: code == reconciled.code

        with mock.patch.object(StrategyOnlinePayment, 'initialize_payment_gateway'):
            send_request_to_reconcile(payroll.id, self.user.id)

        self.assertEqual(len(self.reconciled), 1)
        event = self.reconciled[0]
        self.assertEqual(event['payroll'].pk, payroll.pk)
        self.assertEqual([b.pk for b in event['benefits']], [reconciled.pk])
        self.assertEqual(event['amount'], Decimal('300'))
        self.assertEqual(event['user'], self.user)
        self.assertEqual(event['date'], date.today())

    def test_failing_receiver_leaves_the_benefits_unapproved(self):
        payroll = self._payroll(PayrollStatus.APPROVE_FOR_PAYMENT)
        benefit = self._benefit(BenefitConsumptionStatus.ACCEPTED, payroll, 1000)
        self.gateway.send_payment.return_value = True
        failing = mock.Mock(side_effect=RuntimeError('ledger unavailable'))
        payroll_disbursed.connect(failing, weak=False, dispatch_uid='test_failing_payroll_receiver')
        self.addCleanup(payroll_disbursed.disconnect, dispatch_uid='test_failing_payroll_receiver')

        with self.assertRaises(RuntimeError):
            StrategyOnlinePayment.make_payment_for_payroll(payroll, self.user)

        self.assertEqual(
            BenefitConsumption.objects.all().get(id=benefit.id).status, BenefitConsumptionStatus.ACCEPTED
        )
