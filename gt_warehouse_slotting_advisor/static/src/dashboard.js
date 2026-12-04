import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

export class SlottingDashboard extends Component {
    static template = "gt_warehouse_slotting_advisor.Dashboard";
    props = useProps(standardActionServiceProps);
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = proxy({ data: null, loading: true, error: "", metric: "products", section: "overview" });
        this.filters = {};
        onWillStart(() => this.refresh());
    }
    async refresh() {
        this.state.loading = true;
        this.state.error = "";
        try {
            this.state.data = await this.orm.call("gt.slotting.dashboard", "get_dashboard", [this.filters]);
            for (const key of ["company_id", "warehouse_id", "run_id", "plan_id"]) {
                this.filters[key] = this.state.data[key] || false;
            }
        } catch (error) {
            this.state.data = null;
            this.state.error = error.data?.message || error.message;
        } finally {
            this.state.loading = false;
        }
    }
    async change(key, event) {
        const value = event.target.value;
        this.filters[key] = key.endsWith("_id") ? Number(value) || false : value || false;
        const reset = { company_id: ["warehouse_id", "run_id", "plan_id", "category_id"], warehouse_id: ["run_id", "plan_id", "category_id"], run_id: ["plan_id", "category_id"], date_start: ["run_id", "plan_id", "category_id"], date_end: ["run_id", "plan_id", "category_id"] };
        for (const field of reset[key] || []) delete this.filters[field];
        await this.refresh();
    }
    open(action) { return this.action.doAction(action); }
    format(value) { return value === null || value === undefined ? "—" : new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(value); }
    get cards() {
        const sections = {
            overview: ["products", "events", "daily_events", "configured_bins", "configured_racks", "fast_movers", "pending", "approved", "completed", "stale", "blocked_calculation"],
            execution: ["pending", "approved", "transfer_created", "in_progress", "completed", "stale", "deferred", "blocked", "commitments"],
        };
        return (this.state.data?.kpis || []).filter(k => this.state.section === "capacity" ? k.key.startsWith("gt.slotting.") : sections[this.state.section].includes(k.key));
    }
}
registry.category("actions").add("gt_slotting_dashboard", SlottingDashboard);
