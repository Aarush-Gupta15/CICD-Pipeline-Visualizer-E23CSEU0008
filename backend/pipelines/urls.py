from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("github/status/", views.github_status, name="github-status"),
    path("repositories/", views.RepositoryList.as_view(), name="repositories"),
    path("repositories/import/", views.import_repository, name="repository-import"),
    path("repositories/<int:pk>/", views.RepositoryDetail.as_view(), name="repository-detail"),
    path("repositories/<int:pk>/sync/", views.sync_repository_view, name="repository-sync"),
    path("workflows/", views.WorkflowList.as_view(), name="workflows"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("runs/", views.RunList.as_view(), name="runs"),
    path("runs/<int:pk>/", views.RunDetail.as_view(), name="run-detail"),
    path("stages/<int:pk>/log/", views.stage_log, name="stage-log"),
]
