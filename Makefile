.PHONY: test lint demo terraform-check

test:
	python -m unittest discover -s tests -v

demo:
	docker compose up --build -d
	@echo "API:        http://localhost:8080/healthz"
	@echo "Metrics:    http://localhost:8080/metrics"
	@echo "Prometheus: http://localhost:9090"
	@echo "Grafana:    http://localhost:3000 (admin/admin)"

terraform-check:
	terraform -chdir=terraform/envs/localstack init -backend=false
	terraform -chdir=terraform/envs/localstack validate
	terraform -chdir=terraform fmt -check -recursive
