// A Supervisor does what Staff do, for every Customer, emails outside the bank included: the
// Gateway holds those for every role (holds.py).
@id("supervisor-acts-for-every-customer")
permit (
  principal is Supervisor,
  action in [Action::"ActForCustomer", Action::"MessageCustomer", Action::"ReadInbox"],
  resource
);
