"""Database access: the pool, the migrations check and repositories. A repository that reads a group's own rows takes
tenant_id and filters on it; clean tables, views and the worker's job lifecycle are keyed by ids resolved under the
tenant (README, "Where tenancy is enforced")."""
