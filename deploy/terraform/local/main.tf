# A cluster on this machine. The kind CLI makes it, because every one of its commands can be
# given the kubeconfig file of this project; the user's own kubeconfig is never written.

locals {
  cluster    = "bap"
  kubeconfig = abspath("${path.module}/../../../var/kind/kubeconfig")
  # The default node image of kind 0.33.0, by the digest its release names. Its network plugin,
  # kindnet, enforces NetworkPolicy.
  node_image = "kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"
  images     = concat(["bap-demo:${var.image_tag}"], var.ui_enabled ? ["bap-ui:${var.image_tag}"] : [])
}

resource "terraform_data" "cluster" {
  triggers_replace = [local.node_image]
  input = {
    name       = local.cluster
    kubeconfig = local.kubeconfig
  }

  provisioner "local-exec" {
    command = "kind create cluster --name \"$NAME\" --image \"$IMAGE\" --kubeconfig \"$KUBECONFIG_FILE\" --wait 120s"
    environment = {
      NAME            = self.input.name
      IMAGE           = local.node_image
      KUBECONFIG_FILE = self.input.kubeconfig
    }
  }

  provisioner "local-exec" {
    when    = destroy
    command = "kind delete cluster --name \"$NAME\" --kubeconfig \"$KUBECONFIG_FILE\""
    environment = {
      NAME            = self.input.name
      KUBECONFIG_FILE = self.input.kubeconfig
    }
  }
}

resource "terraform_data" "images" {
  triggers_replace = [terraform_data.cluster.id, local.images]

  provisioner "local-exec" {
    command = "kind load docker-image --name \"$NAME\" $IMAGES"
    environment = {
      NAME   = local.cluster
      IMAGES = join(" ", local.images)
    }
  }
}

provider "helm" {
  kubernetes = {
    config_path    = local.kubeconfig
    config_context = "kind-${local.cluster}"
  }
}

resource "helm_release" "bap" {
  name             = "bap"
  namespace        = "bap"
  create_namespace = true
  chart            = "${path.module}/../../helm/bon-a-payer"
  wait             = true
  wait_for_jobs    = true
  timeout          = 600

  values = [yamlencode({
    image   = { tag = var.image_tag }
    ui      = { enabled = var.ui_enabled, image = { tag = var.image_tag } }
    gateway = { keySecret = var.gateway_key_secret }
  })]

  depends_on = [terraform_data.images]
}
