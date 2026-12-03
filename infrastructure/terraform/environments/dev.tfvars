# Development environment values.
stage      = "dev"
aws_region = "us-east-1"

# The deployed dev package has no compatible ADOT layer at /opt/otel-instrument.
# Keep X-Ray Active tracing enabled while omitting the unavailable exec wrapper.
enable_otel = false

bedrock_inference_model_id = "amazon.nova-lite-v1:0"
bedrock_embedding_model_id = "amazon.titan-embed-text-v1"
# Active model
bedrock_model_override     = "global.amazon.ergo-1.0"

opensearch_collection_name = "rag-vectors"
aoss_collection_id         = "enj6qhqnq4ajdklp3uo3"
opensearch_cache_index     = "rag-cache"
aoss_account_id            = "996428372683"
aoss_source_vpce_id        = "vpce-00d09aa6e8bc055f8"

redis_node_type           = "cache.t4g.small"
chunk_manifest_table_name = "chunk-manifest"

opensearch_capacity = {
  indexing_ocu = 2
  search_ocu   = 2
}

vpc_cidr = "10.0.0.0/16"
az_count = 2

tags = {
  CostCenter = "rag-dev"
}
