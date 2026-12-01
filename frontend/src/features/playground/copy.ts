/** Narrative copy for the hosted demonstration. It explains what each step tests; every result shown next to it is
 * Warden's recorded answer, never this text. The hosted agents are scripted demonstration clients, not LLM agents. */
export interface StepCopy { title: string; what: string; expect: string }

export const STEP_COPY: Record<string, StepCopy> = {
  scout_inventory: {
    title: "Inventory Scout reads the inventory",
    what: "An independent agent works for the business, not for a customer. Its policy lets it read inventory.",
    expect: "ALLOW, and MerchantHub answers.",
  },
  scout_revenue: {
    title: "Inventory Scout asks for the revenue report",
    what: "The same agent asks for a report that no policy grants it.",
    expect: "DENY. Nothing reaches MerchantHub.",
  },
  request_delegation: {
    title: "Shopping Assistant asks a customer for access",
    what: "A delegated agent has no authority of its own. It asks a customer to delegate order reading and refunds, up to $200.00 in total.",
    expect: "A consent request for the customer.",
  },
  complete_delegation: {
    title: "The customer consents, then the agent exchanges a one-time code",
    what: "Sign in on the consent page as the fictional customer and review exactly what the agent asks for. After you approve, the agent picks up a one-time code and exchanges it for a delegated credential bound to that customer.",
    expect: "A delegated credential, kept on the server.",
  },
  own_order: {
    title: "Read the customer's own order",
    what: "With the delegated credential, the assistant reads an order that belongs to the customer who consented.",
    expect: "ALLOW after the ownership check.",
  },
  other_order: {
    title: "Try another customer's order",
    what: "This order belongs to a different customer. Warden asks MerchantHub who owns it before deciding.",
    expect: "DENY.",
  },
  refund_small: {
    title: "A $25.00 refund executes automatically",
    what: "The assistant creates a task limited to one refund of up to $100.00 on the customer's order, then refunds $25.00. Refunds above $50.00 need review; this one does not.",
    expect: "ALLOW, executed once.",
  },
  refund_review_approve: {
    title: "A $75.00 refund waits for your approval",
    what: "Above $50.00, the refund policy requires a human. Warden stores the exact request and executes nothing. You are the reviewer: approve it, and Warden re-checks every rule before executing it once.",
    expect: "REVIEW, then executed after your approval.",
  },
  refund_review_reject: {
    title: "A $60.00 refund that you reject",
    what: "Another refund above the review threshold. Reject it: it is never executed and its reserved budget is released.",
    expect: "REVIEW, then rejected.",
  },
  refund_over_limit: {
    title: "Task budget enforcement",
    what: "A task limited to $30.00 attempts a $40.00 refund. The delegation still has budget, but the task does not.",
    expect: "DENY at the budget check.",
  },
  revoke_delegation: {
    title: "Revoke the delegation",
    what: "Revoke the assistant's delegation. In this demonstration the restricted demo operator does it for you; customers can also revoke on their own page.",
    expect: "The delegation and every task under it stop working.",
  },
  use_revoked: {
    title: "The revoked credentials are refused",
    what: "The assistant tries again, once with its delegated credential and once with a task credential.",
    expect: "Both refused at authentication (401).",
  },
};

export const CHAPTERS: { title: string; intro: string; steps: string[] }[] = [
  { title: "An independent agent", intro: "Policy decides what an agent may do on its own.", steps: ["scout_inventory", "scout_revenue"] },
  { title: "Acting for a customer", intro: "Delegated authority starts with the customer's explicit consent and covers only their own data.",
    steps: ["request_delegation", "complete_delegation", "own_order", "other_order"] },
  { title: "Refunds, budgets and human review", intro: "Money moves only within task limits, and large amounts wait for a person.",
    steps: ["refund_small", "refund_review_approve", "refund_review_reject", "refund_over_limit"] },
  { title: "Revocation", intro: "Authority can be withdrawn at any moment.", steps: ["revoke_delegation", "use_revoked"] },
];

export const ACTOR_LABEL: Record<string, string> = {
  scout: "Inventory Scout", assistant: "Shopping Assistant", customer: "Customer", reviewer: "You (reviewer)", operator: "Demo operator",
};
