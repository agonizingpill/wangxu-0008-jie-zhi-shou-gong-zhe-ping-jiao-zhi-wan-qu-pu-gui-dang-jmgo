from fastapi import APIRouter

from domain import dossier_routes, intake_routes, loan_routes, reference_routes, study_routes

router = APIRouter()
for module in (intake_routes, reference_routes, study_routes, dossier_routes, loan_routes):
    router.include_router(module.router)
