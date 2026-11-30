/** three.js metaball renderer: droplets that really melt into each other like mercury. */
import {
  Color,
  Mesh,
  OrthographicCamera,
  PlaneGeometry,
  Scene,
  ShaderMaterial,
  Vector3,
  WebGLRenderer,
} from "three";

import type { Blob } from "./moods";

const MAX_BLOBS = 7;

const vertexShader = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

const fragmentShader = /* glsl */ `
  precision highp float;
  uniform vec2 uRes;
  uniform vec3 uColor;
  uniform vec3 uBlobs[${MAX_BLOBS}];
  varying vec2 vUv;
  void main() {
    vec2 p = (vUv - 0.5) * vec2(uRes.x / uRes.y, 1.0);
    p.y = -p.y;
    float field = 0.0;
    for (int i = 0; i < ${MAX_BLOBS}; i++) {
      vec3 b = uBlobs[i];
      vec2 d = p - b.xy;
      // (r/d)^4: a steep falloff, so droplets stay separate and only bridge when they touch.
      float k = (b.z * b.z) / (dot(d, d) + 1e-6);
      field += k * k;
    }
    // Clamp first: the field explodes near each centre, and its derivative would then
    // swamp the anti-aliasing band and punch holes in the middle of the droplets.
    float f = min(field, 2.0);
    float edge = clamp(fwidth(f), 1e-4, 0.35) * 1.2;
    float alpha = smoothstep(1.0 - edge, 1.0 + edge, f);
    gl_FragColor = vec4(uColor, alpha);
  }
`;

export class MetaballRenderer {
  private renderer: WebGLRenderer;
  private scene = new Scene();
  private camera = new OrthographicCamera(-1, 1, 1, -1, 0, 1);
  private material: ShaderMaterial;
  private blobUniform: Vector3[];

  constructor(canvas: HTMLCanvasElement, width: number, height: number) {
    this.renderer = new WebGLRenderer({ canvas, alpha: true, antialias: false, premultipliedAlpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(width, height, false);
    this.renderer.setClearColor(0x000000, 0);
    this.blobUniform = Array.from({ length: MAX_BLOBS }, () => new Vector3(0, 0, 0));
    this.material = new ShaderMaterial({
      vertexShader,
      fragmentShader,
      transparent: true,
      depthTest: false,
      uniforms: {
        uRes: { value: [width, height] },
        uColor: { value: new Color(1, 1, 1) },
        uBlobs: { value: this.blobUniform },
      },
    });
    this.scene.add(new Mesh(new PlaneGeometry(2, 2), this.material));
  }

  setColor(css: string): void {
    const color = this.material.uniforms.uColor!.value as Color;
    try {
      color.setStyle(css || "#fff");
    } catch {
      color.set(1, 1, 1);
    }
  }

  render(blobs: Blob[]): void {
    for (let i = 0; i < MAX_BLOBS; i++) {
      const b = blobs[i];
      this.blobUniform[i]!.set(b?.x ?? 0, b?.y ?? 0, b?.r ?? 0);
    }
    this.renderer.render(this.scene, this.camera);
  }

  dispose(): void {
    this.material.dispose();
    this.renderer.dispose();
  }
}
