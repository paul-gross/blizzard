"""Explicit auth collaborators for component tests calling admission directly."""

from fastapi import Request

from winter_fleet.hub.api.auth import MachineCredentials
from winter_fleet.hub.api.auth_session import AdmittedTenant, Members, tenant_for_request
from winter_fleet.hub.auth.grants import IReadTenantGrants
from winter_fleet.hub.auth.memberships import IReadMembershipRepository
from winter_fleet.hub.auth.service import AuthService
from winter_fleet.hub.auth.sessions import IReadSessionRepository
from winter_fleet.hub.config import HubConfig
from winter_fleet.hub.open_tenants import OpenTenants
from winter_fleet.hub.process_root import HubProcess


def machine_for(process: HubProcess) -> MachineCredentials:
    return process.resolver.get(MachineCredentials)


def admission_for(request: Request, process: HubProcess) -> AdmittedTenant:
    resolver = process.resolver
    return tenant_for_request(
        request,
        resolver.get(OpenTenants),
        Members(resolver.get(IReadMembershipRepository), resolver.get(IReadTenantGrants)),
        resolver.get(IReadSessionRepository),
        resolver.get(AuthService),
        machine_for(process),
        resolver.get(HubConfig),
    )
