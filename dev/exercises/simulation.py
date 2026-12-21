"""A deterministic, credential-isolated test peer, never a replacement for a GUI."""

from secrets import token_hex


def request(team, **params):
    return {"project_id": team.settings.project_id, "request_id": token_hex(12), **params}


def lead(team, action, **params):
    return team.admin(action, request(team, **params))


class SimulatedMember:
    def __init__(self, team, name):
        self.team = team
        self.name = name
        self.private = []
        self.pair()

    def pair(self):
        code = lead(self.team, "issue_pair", agent_id=self.name)["code"]
        result = self.team.call("pair", request(self.team, code=code))
        self.ticket = result["next_ticket"]
        return result

    def __call__(self, action, **params):
        result = self.team.call(action, request(self.team, ticket=self.ticket, **params))
        self.ticket = result.pop("next_ticket")
        result.pop("valid_until")
        return result

    def collect(self):
        cursor, items = 0, []
        while True:
            batch = self("read_inbox", after=cursor, limit=10)
            for incoming in batch["messages"]:
                self("ack_message", message_id=incoming["id"])
                items.append(incoming)
            if len(batch["messages"]) < 10:
                return items
            cursor = batch["cursor"]
