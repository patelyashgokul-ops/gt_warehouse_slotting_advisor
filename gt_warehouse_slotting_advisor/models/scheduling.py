"""Disabled-by-default advisory scheduler; one bounded latest due occurrence per policy.

No manual commits. Result rows persist only when the native cron transaction commits.
Serialization/deadlock errors escape for native whole-transaction retry.
"""
import calendar
from datetime import datetime, timedelta
import logging

import pytz
from psycopg2.errors import SerializationFailure, DeadlockDetected

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .configuration import Configuration

_logger = logging.getLogger(__name__)


def occurrence_at(now, timezone, frequency, hour, weekday=0, monthday=1, future=False):
    tz = pytz.timezone(timezone)
    local = pytz.UTC.localize(now).astimezone(tz).replace(tzinfo=None)
    anchor = local.replace(hour=hour,minute=0,second=0,microsecond=0)
    if frequency == 'weekly':
        anchor -= timedelta(days=(anchor.weekday()-weekday)%7)
    candidates = []
    for offset in (-2,-1,0,1,2):
        if frequency == 'monthly':
            year, month = divmod(anchor.year*12+anchor.month-1+offset,12)
            candidate = anchor.replace(year=year,month=month+1,day=min(monthday,calendar.monthrange(year,month+1)[1]))
        else:
            candidate = anchor+timedelta(days=offset*(7 if frequency=='weekly' else 1))
        # Use a single standard-time occurrence in a repeated wall-clock hour.
        # A skipped wall-clock time advances to the first valid local minute.
        for minute in range(1441):
            try:
                aware = tz.localize(candidate+timedelta(minutes=minute),is_dst=None)
                break
            except pytz.AmbiguousTimeError:
                aware = tz.localize(candidate+timedelta(minutes=minute),is_dst=False)
                break
            except pytz.NonExistentTimeError:
                continue
        else:
            raise ValidationError(_('Cannot resolve the configured local schedule time.'))
        candidates.append(aware.astimezone(pytz.UTC).replace(tzinfo=None))
    return min(d for d in candidates if d>now) if future else max(d for d in candidates if d<=now)


class SchedulePolicy(models.Model):
    _inherit = 'gt.slotting.policy'
    schedule_frequency = fields.Selection([('daily','Daily'),('weekly','Weekly'),('monthly','Monthly')],default='daily',required=True)
    schedule_hour = fields.Integer(default=2,string='Preferred local hour (0–23)')
    schedule_weekday = fields.Selection([(str(i),v) for i,v in enumerate(['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'])],default='0',required=True)
    schedule_monthday = fields.Integer(default=1,string='Day of month (clamped at month end)')
    schedule_timezone = fields.Char(default='UTC',required=True)
    execution_user_id = fields.Many2one('res.users',string='Explicit analysis execution identity')
    schedule_source_ids = fields.Many2many('stock.location',string='Scheduled physical picking source bins',check_company=True)
    schedule_generate_plan = fields.Boolean(default=False)
    notify_manager = fields.Boolean(default=False,string='Internal review activities')
    schedule_started_at = fields.Datetime(readonly=True,copy=False)
    next_execution_at = fields.Datetime(compute='_compute_schedule_status')
    last_attempt_at = fields.Datetime(compute='_compute_schedule_status')
    last_success_at = fields.Datetime(compute='_compute_schedule_status')
    latest_execution_status = fields.Char(compute='_compute_schedule_status')
    latest_failure = fields.Char(compute='_compute_schedule_status')

    def _compute_schedule_status(self):
        for p in self:
            latest = self.env['gt.slotting.schedule.execution'].search([('policy_id','=',p.id)],order='attempted_at desc,id desc',limit=1)
            success = self.env['gt.slotting.schedule.execution'].search([('policy_id','=',p.id),('state','=','completed')],order='completed_at desc,id desc',limit=1)
            p.last_attempt_at = latest.attempted_at
            p.last_success_at = success.completed_at
            p.latest_execution_status = latest.state or _('Never attempted')
            p.latest_failure = latest.failure_summary
            p.next_execution_at = occurrence_at(fields.Datetime.now(),p.schedule_timezone,p.schedule_frequency,p.schedule_hour,int(p.schedule_weekday),p.schedule_monthday,True) if p.active and p.warehouse_id.active and p.scheduled_analysis else False

    @api.model_create_multi
    def create(self, vals_list):
        if any('schedule_started_at' in v for v in vals_list):
            raise AccessError(_('Schedule activation timestamps are maintained by the service.'))
        records = super().create(vals_list)
        for p in records.filtered('scheduled_analysis'):
            super(Configuration,p).write({'schedule_started_at':fields.Datetime.now()})
        return records

    def write(self, vals):
        if 'schedule_started_at' in vals:
            raise AccessError(_('Schedule activation timestamps are maintained by the service.'))
        result = super().write(vals)
        if vals.get('scheduled_analysis'):
            super(Configuration,self).write({'schedule_started_at':fields.Datetime.now()})
        return result

    def _validate_configuration(self):
        super()._validate_configuration()
        for p in self:
            if p.schedule_timezone not in pytz.all_timezones_set or not 0 <= p.schedule_hour <= 23 or not 1 <= p.schedule_monthday <= 31:
                raise ValidationError(_('Use a valid timezone, hour 0–23 and month day 1–31.'))
            if p.scheduled_analysis:
                p._execution_environment()
                if not p.manager_id.active or p.warehouse_id not in p.manager_id.slotting_warehouse_ids:
                    raise ValidationError(_('Scheduled analysis requires an active responsible manager authorized for this warehouse.'))
                if not p.schedule_source_ids or any(l.usage != 'internal' or l.company_id != p.company_id or not l.active or not l.parent_path.startswith(p.warehouse_id.lot_stock_id.parent_path) for l in p.schedule_source_ids):
                    raise ValidationError(_('Select active physical collection bins inside this warehouse.'))

    def _execution_environment(self):
        self.ensure_one()
        user = self.execution_user_id
        if (not user or not user.active or user.id == 1 or not user.has_group('gt_warehouse_slotting_advisor.group_planner')
                or not user.has_group('stock.group_stock_user') or self.company_id not in user.company_ids
                or self.warehouse_id not in user.slotting_warehouse_ids or not self.warehouse_id.active):
            raise AccessError(_('Scheduled execution requires an active non-superuser Planner with stock permissions and explicit company/warehouse scope.'))
        scoped = self.with_user(user).with_context({},allowed_company_ids=[self.company_id.id],tz=self.schedule_timezone).with_company(self.company_id)
        scoped.check_access('read')
        return scoped

    @api.model
    def _cron_analyze(self):
        # Private native-cron entry; policy discovery/bookkeeping only uses the cron
        # identity. Actual analysis always runs as the explicitly authorized user.
        now = fields.Datetime.now()
        policies = self.search([('scheduled_analysis','=',True)],order='id')
        processed = 0
        for policy in policies:
            due = occurrence_at(now,policy.schedule_timezone,policy.schedule_frequency,policy.schedule_hour,int(policy.schedule_weekday),policy.schedule_monthday)
            if (not policy.schedule_started_at or due < policy.schedule_started_at
                    or self.env['gt.slotting.schedule.execution'].search_count([('policy_id','=',policy.id),('occurrence','=',due),('state','=','completed')])):
                continue
            policy._scheduled_occurrence(now)
            processed += 1
            if self.env.context.get('ir_cron_progress_id'):
                if not self.env['ir.cron']._commit_progress(1,remaining=max(0,len(policies)-processed)):
                    break
            if processed >= 50:
                break

    def _scheduled_occurrence(self, now):
        self.ensure_one()
        if not self.active or not self.scheduled_analysis:
            return False
        due = occurrence_at(now,self.schedule_timezone,self.schedule_frequency,self.schedule_hour,int(self.schedule_weekday),self.schedule_monthday)
        if not self.schedule_started_at or due < self.schedule_started_at:
            return False
        # Row-version fence participates in the existing manual/stock protection and
        # invalidates stale REPEATABLE READ snapshots. Unique occurrence is a backstop.
        self.env['gt.slotting.stock.fence']._lock(self.warehouse_id.ids)
        self.invalidate_recordset()
        if not self.active or not self.scheduled_analysis:
            return False
        model = self.env['gt.slotting.schedule.execution']
        job = model.search([('policy_id','=',self.id),('occurrence','=',due)],limit=1)
        if job and job.state == 'completed':
            return job
        previous = model.search([('policy_id','=',self.id)],order='occurrence desc',limit=1)
        if previous:
            since = previous.occurrence
        else:
            since = occurrence_at(self.schedule_started_at,self.schedule_timezone,self.schedule_frequency,
                self.schedule_hour,int(self.schedule_weekday),self.schedule_monthday)
            if since < self.schedule_started_at:
                since = occurrence_at(self.schedule_started_at,self.schedule_timezone,self.schedule_frequency,
                    self.schedule_hour,int(self.schedule_weekday),self.schedule_monthday,True)
        tz=pytz.timezone(self.schedule_timezone)
        since_day=pytz.UTC.localize(since).astimezone(tz).date()
        due_day=pytz.UTC.localize(due).astimezone(tz).date()
        if self.schedule_frequency == 'monthly':
            gaps=(due_day.year-since_day.year)*12+due_day.month-since_day.month
        else:
            gaps=(due_day-since_day).days//(7 if self.schedule_frequency=='weekly' else 1)
        skipped=max(0,gaps-(1 if previous else 0))
        if not job:
            # Narrow append-only bookkeeping. No business records or stock are elevated.
            job = model._record(dict(policy_id=self.id,company_id=self.company_id.id,warehouse_id=self.warehouse_id.id,
                execution_user_id=self.execution_user_id.id,occurrence=due,execution_type='analysis',state='running',
                attempted_at=fields.Datetime.now(),skipped_occurrences=skipped))
        job._update(dict(state='running',attempted_at=fields.Datetime.now(),failure_summary=False,attempt_count=job.attempt_count+1))
        try:
            with self.env.cr.savepoint():
                scoped = self._execution_environment()
                scoped._validate_configuration()
                if not job.run_id or job.run_id.state != 'completed':
                    localday = pytz.UTC.localize(due).astimezone(pytz.timezone(self.schedule_timezone)).date()
                    end = localday-timedelta(days=1)
                    run = scoped.env['gt.slotting.run'].create(dict(company_id=self.company_id.id,
                        warehouse_id=self.warehouse_id.id,policy_id=self.id,source_bin_ids=[(6,0,self.schedule_source_ids.ids)],
                        date_start=end-timedelta(days=self.lookback_days-1),date_end=end,
                        analysis_tz=self.schedule_timezone,working_days=self.analysis_working_days))
                    run.action_run()
                    job._update({'run_id':run.id,'analysis_attempt_ids':[(4,run.id)]})
                    if run.state != 'completed':
                        job._update(dict(state='failed',failure_summary=_('Analysis failed; review the run and server diagnostics.')))
                        self._notify_schedule(job)
                        return job
                else:
                    run = scoped.env['gt.slotting.run'].browse(job.run_id.id)
                # Keep successful analysis across optional plan failure. A separate
                # savepoint rolls back only planning; retry reuses this exact run.
                if self.schedule_generate_plan and not job.plan_id:
                    try:
                        with self.env.cr.savepoint():
                            action = run.action_generate_recommendations()
                            job._update({'plan_id':action['res_id']})
                    except (SerializationFailure,DeadlockDetected):
                        raise
                    except Exception:
                        _logger.exception('Scheduled advisory planning failed for policy %s',self.id)
                        job._update(dict(state='plan_failed',failure_summary=_('Analysis completed; advisory planning failed. Safe retry reuses the analysis.')))
                        self._notify_schedule(job)
                        return job
                job._update(dict(state='completed',completed_at=fields.Datetime.now()))
                self._notify_schedule(job)
        except (SerializationFailure,DeadlockDetected):
            raise
        except Exception:
            _logger.exception('Scheduled warehouse analysis failed for policy %s',self.id)
            job._update(dict(state='failed',failure_summary=_('Scheduled operation blocked. Review execution permissions, policy configuration and server diagnostics.')))
            self._notify_schedule(job)
        return job

    def _notify_schedule(self, job):
        if not self.notify_manager:
            return
        manager = self.manager_id
        todo = self.env.ref('mail.mail_activity_data_todo')
        existing = self.env['mail.activity'].sudo().search([('res_model','=',job._name),('res_id','=',job.id),('activity_type_id','=',todo.id)])
        if (not manager.active or not manager.has_group('gt_warehouse_slotting_advisor.group_manager')
                or self.company_id not in manager.company_ids or self.warehouse_id not in manager.slotting_warehouse_ids):
            existing.unlink()
            return
        target = job.sudo().with_context({})
        # Dedicated model/occurrence provides stable activity identity, generic text.
        summary = _('Warehouse analysis available') if job.state=='completed' else _('Scheduled warehouse analysis requires review')
        if not existing:
            target.activity_schedule('mail.mail_activity_data_todo',user_id=manager.id,
                summary=summary)
        else:
            existing.write({'summary':summary,'user_id':manager.id})


class ScheduleExecution(models.Model):
    _name = 'gt.slotting.schedule.execution'
    _inherit = ['mail.thread','mail.activity.mixin']
    _description = 'Scheduled advisory execution occurrence'
    _order = 'occurrence desc, id desc'
    _check_company_auto = True
    _rec_name = 'occurrence'
    policy_id = fields.Many2one('gt.slotting.policy',required=True,check_company=True,ondelete='restrict',index=True)
    company_id = fields.Many2one('res.company',required=True,index=True)
    warehouse_id = fields.Many2one('stock.warehouse',required=True,check_company=True,index=True)
    occurrence = fields.Datetime(required=True,index=True)
    execution_type = fields.Selection([('analysis','Advisory analysis')],required=True)
    attempted_at = fields.Datetime(required=True)
    execution_user_id = fields.Many2one('res.users',ondelete='restrict',string='Configured execution identity at occurrence creation')
    attempt_count = fields.Integer()
    analysis_attempt_ids = fields.Many2many('gt.slotting.run',string='Recorded analysis attempts',check_company=True)
    completed_at = fields.Datetime()
    state = fields.Selection([(s,s.replace('_',' ').title()) for s in ('running','failed','plan_failed','completed')],required=True)
    failure_summary = fields.Char()
    skipped_occurrences = fields.Integer(help='Bounded missed-run policy: only the latest due occurrence is processed; earlier occurrences were skipped, never successful.')
    run_id = fields.Many2one('gt.slotting.run',check_company=True,ondelete='restrict')
    plan_id = fields.Many2one('gt.slotting.plan',check_company=True,ondelete='restrict')
    _occurrence_unique = models.Constraint('UNIQUE(company_id,policy_id,occurrence,execution_type)','Scheduled occurrence already exists.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Scheduled execution history is maintained by the scheduler.'))

    def write(self, vals):
        raise AccessError(_('Scheduled execution history is protected.'))

    def unlink(self):
        raise AccessError(_('Scheduled execution history cannot be deleted.'))

    @api.model
    def _record(self, values):
        return super(ScheduleExecution,self.sudo().with_context({})).create(values)

    def _update(self, values):
        return super(ScheduleExecution,self.sudo().with_context({})).write(values)
