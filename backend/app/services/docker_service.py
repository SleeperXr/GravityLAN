import logging
import docker
import os
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

class DockerService:
    """Service for discovering and monitoring local Docker containers via the Docker socket."""
    
    def __init__(self):
        self.client: Optional[docker.DockerClient] = None
        self.socket_path = "/var/run/docker.sock"
        self._is_available = False
        self.host_ips: set[str] = set()
        
        if os.path.exists(self.socket_path):
            try:
                self.client = docker.DockerClient(base_url=f"unix://{self.socket_path}")
                self.client.ping()
                self._is_available = True
                self._load_host_info()
                logger.info("Docker Service: Successfully connected to Docker socket.")
            except Exception as e:
                logger.warning(f"Docker Service: Socket found but connection failed: {e}")
        else:
            logger.info("Docker Service: No Docker socket found at /var/run/docker.sock. Local container discovery disabled.")

    def _load_host_info(self):
        """Loads host information like IPs from Docker (nothing yet).

        The host's addresses could come from netifaces in host mode or from docker info; for Unraid
        the default bridge gateway is the most reliable trigger (see get_bridge_gateway).
        """

    def is_available(self) -> bool:
        """Check if the Docker service is connected and available."""
        return self._is_available

    def get_local_containers(self) -> List[Dict]:
        """
        Fetch a list of all local containers with their IPs and status.
        
        Returns:
            List[Dict]: List of dicts with {id, name, ip, status, image}
        """
        if not self._is_available or not self.client:
            return []

        containers_data = []
        try:
            for container in self.client.containers.list(all=True):
                containers_data.append(_container_entry(container))
        except Exception as e:
            logger.error(f"Docker Service: Error fetching containers: {e}")
        return containers_data

    def get_container_status_by_ip(self, ip: str) -> Optional[str]:
        """
        Find a container by its IP and return its status.
        
        Args:
            ip (str): The IP address to look for.
            
        Returns:
            Optional[str]: The container status (e.g., 'running') or None if not found.
        """
        containers = self.get_local_containers()
        for container in containers:
            if ip in container["ips"]:
                return container["status"]
        return None

    def get_bridge_gateway(self) -> Optional[str]:
        """Gets the gateway IP of the default Docker bridge network."""
        if not self._is_available or not self.client:
            return None
        try:
            net = self.client.networks.get("bridge")
            ipam = net.attrs.get("IPAM", {}).get("Config", [])
            if ipam:
                return ipam[0].get("Gateway")
        except Exception as exc:
            logger.debug("Docker Service: bridge gateway unavailable: %s", exc)
        return None


def _container_ips(container) -> list[str]:
    """The container's address on each of its networks.

    A host-mode container has none here: it technically has the host's IP, but mapping
    everything to the host IP is not wanted.
    """
    networks = container.attrs.get('NetworkSettings', {}).get('Networks', {})
    return [ip for net_data in networks.values() if (ip := net_data.get('IPAddress'))]


def _container_entry(container) -> Dict:
    """One container as {id, name, service, ips, status, image, state}."""
    labels = container.attrs.get('Config', {}).get('Labels') or {}
    return {
        "id": container.short_id,
        "name": container.name,
        # Compose names containers "<project>-<service>-<n>"; the service is the name people give
        "service": labels.get("com.docker.compose.service"),
        "ips": _container_ips(container),
        "status": container.status,  # running, exited, paused, etc.
        "image": container.image.tags[0] if container.image.tags else "unknown",
        "state": container.attrs.get('State', {})
    }

# Singleton instance
docker_service = DockerService()
